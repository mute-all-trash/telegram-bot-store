import json
from uuid import uuid4

import pytest

from app.core.config import settings
from app.services import payment_events
from app.services.payment_events import (
    drain_payment_spool,
    enqueue_payment_event,
    payment_outcome_message,
)


@pytest.mark.asyncio
async def test_enqueue_falls_back_to_spool_and_drain_imports(monkeypatch, tmp_path) -> None:
    spool = tmp_path / "payment-spool.jsonl"
    monkeypatch.setattr(settings, "payment_spool_path", str(spool))

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(payment_events.asyncio, "sleep", no_sleep)

    async def failing_insert(external_id: str, payload: dict) -> None:
        raise RuntimeError("database is down")

    monkeypatch.setattr(payment_events, "_insert_event_once", failing_insert)
    payload = {
        "payment_id": str(uuid4()),
        "telegram_user_id": 42,
        "currency": "EUR",
        "total_amount": 1990,
        "telegram_charge_id": "tg-spool-1",
        "provider_charge_id": None,
        "chat_id": 42,
    }

    result = await enqueue_payment_event(external_id="tg-spool-1", payload=payload)

    assert result == "spooled"
    lines = spool.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {"external_id": "tg-spool-1", "payload": payload}
    ]

    inserted: list[tuple[str, dict]] = []

    async def fake_insert(external_id: str, stored_payload: dict) -> None:
        inserted.append((external_id, stored_payload))

    monkeypatch.setattr(payment_events, "_insert_event_once", fake_insert)

    assert await drain_payment_spool() == 1
    assert inserted == [("tg-spool-1", payload)]
    assert not spool.exists()


@pytest.mark.asyncio
async def test_drain_keeps_entries_that_database_still_rejects(
    monkeypatch, tmp_path
) -> None:
    spool = tmp_path / "payment-spool.jsonl"
    spool.write_text(
        "\n".join(
            [
                json.dumps({"external_id": "ok", "payload": {"payment_id": "1"}}),
                json.dumps({"external_id": "broken", "payload": {"payment_id": "2"}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "payment_spool_path", str(spool))
    async def selective_insert(external_id: str, _payload: dict) -> None:
        if external_id == "broken":
            raise RuntimeError("still unavailable")

    monkeypatch.setattr(payment_events, "_insert_event_once", selective_insert)

    assert await drain_payment_spool() == 1
    remaining = spool.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["external_id"] for line in remaining] == ["broken"]


def test_payment_outcome_messages_cover_every_processing_outcome() -> None:
    for outcome in ("paid", "manual_review", "duplicate"):
        assert payment_outcome_message(outcome)
