from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.v1.admin_auth import login
from app.core.config import settings
from app.db.models import AdminAuditLog, AdminLoginFailure, AdminUser, PaymentEvent
from app.schemas.admin import AdminLogin
from app.security.admin_auth import hash_password
from app.services import payment_events
from app.services.payment_events import enqueue_payment_event, process_due_payment_events
from app.services.payments import PaymentError


def _request(ip_address: str) -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=ip_address))


async def _seed_owner(session_factory) -> None:
    async with session_factory() as session:
        async with session.begin():
            session.add(
                AdminUser(
                    email="owner@example.com",
                    full_name="Owner",
                    password_hash=hash_password("owner-password-123"),
                    role="owner",
                    is_active=True,
                )
            )


@pytest.mark.asyncio
async def test_admin_login_rate_limit_blocks_and_records_failures(
    session_factory, monkeypatch
) -> None:
    await _seed_owner(session_factory)
    monkeypatch.setattr(settings, "admin_login_max_attempts", 2)
    monkeypatch.setattr(settings, "admin_login_ip_max_attempts", 100)
    monkeypatch.setattr(settings, "admin_login_window_seconds", 900)
    wrong = AdminLogin(email="owner@example.com", password="wrong-password")

    for _ in range(2):
        async with session_factory() as session:
            with pytest.raises(HTTPException) as exc_info:
                await login(payload=wrong, request=_request("203.0.113.10"), session=session)
            assert exc_info.value.status_code == 401

    async with session_factory() as session:
        failures = list((await session.execute(select(AdminLoginFailure))).scalars().all())
        assert len(failures) == 2

    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc_info:
            await login(
                payload=AdminLogin(email="owner@example.com", password="owner-password-123"),
                request=_request("203.0.113.10"),
                session=session,
            )
        assert exc_info.value.status_code == 429
        assert int(exc_info.value.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_successful_login_clears_email_failures_and_audits(
    session_factory, monkeypatch
) -> None:
    await _seed_owner(session_factory)
    monkeypatch.setattr(settings, "admin_login_max_attempts", 10)
    monkeypatch.setattr(settings, "admin_login_ip_max_attempts", 100)

    async with session_factory() as session:
        with pytest.raises(HTTPException):
            await login(
                payload=AdminLogin(email="owner@example.com", password="wrong-password"),
                request=_request("203.0.113.20"),
                session=session,
            )

    async with session_factory() as session:
        response = await login(
            payload=AdminLogin(email="owner@example.com", password="owner-password-123"),
            request=_request("203.0.113.21"),
            session=session,
        )
        assert response.access_token

    async with session_factory() as session:
        failures = list((await session.execute(select(AdminLoginFailure))).scalars().all())
        assert failures == []
        audit_actions = list(
            (await session.execute(select(AdminAuditLog.action))).scalars().all()
        )
        assert "admin.login_succeeded" in audit_actions


@pytest.mark.asyncio
async def test_payment_event_worker_retries_and_marks_permanent_failures(
    session_factory, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(payment_events, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(settings, "payment_spool_path", str(tmp_path / "spool.jsonl"))
    monkeypatch.setattr(settings, "payment_worker_max_attempts", 3)
    payload = {
        "payment_id": str(uuid4()),
        "telegram_user_id": 42,
        "currency": "EUR",
        "total_amount": 1990,
        "telegram_charge_id": "tg-event-1",
        "provider_charge_id": None,
        "chat_id": 42,
    }

    assert await enqueue_payment_event(external_id="tg-event-1", payload=payload) == "stored"
    assert await enqueue_payment_event(external_id="tg-event-1", payload=payload) == "stored"
    async with session_factory() as session:
        events = list((await session.execute(select(PaymentEvent))).scalars().all())
        assert len(events) == 1

    calls: list[dict] = []

    async def flaky_record(_session, **kwargs) -> str:
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("temporary database error")
        return "paid"

    monkeypatch.setattr(payment_events, "record_successful_telegram_payment", flaky_record)
    assert await process_due_payment_events() == 1

    async with session_factory() as session:
        event = (
            await session.execute(select(PaymentEvent).where(PaymentEvent.external_id == "tg-event-1"))
        ).scalar_one()
        assert event.status == "pending"
        assert event.attempts == 1
        assert event.last_error is not None and "temporary database error" in event.last_error
        event.available_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    assert await process_due_payment_events() == 1
    async with session_factory() as session:
        event = (
            await session.execute(select(PaymentEvent).where(PaymentEvent.external_id == "tg-event-1"))
        ).scalar_one()
        assert event.status == "processed"
        assert event.attempts == 2
        assert event.processed_at is not None
        assert event.payload["outcome"] == "paid"

    bad_payload = {**payload, "telegram_charge_id": "tg-event-bad"}
    assert await enqueue_payment_event(external_id="tg-event-bad", payload=bad_payload) == "stored"

    async def permanently_broken_record(_session, **kwargs) -> str:
        if kwargs["telegram_charge_id"] == "tg-event-bad":
            raise PaymentError("amount mismatch")
        raise AssertionError("Unexpected event")

    monkeypatch.setattr(
        payment_events, "record_successful_telegram_payment", permanently_broken_record
    )
    assert await process_due_payment_events() == 1
    async with session_factory() as session:
        event = (
            await session.execute(select(PaymentEvent).where(PaymentEvent.external_id == "tg-event-bad"))
        ).scalar_one()
        assert event.status == "failed"
        assert event.attempts == 1
        assert event.last_error is not None and "amount mismatch" in event.last_error
