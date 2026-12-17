import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from aiogram import Bot
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import PaymentEvent
from app.db.session import AsyncSessionFactory
from app.services.payments import PaymentError, record_successful_telegram_payment

logger = logging.getLogger(__name__)

_SPOOL_LOCK = asyncio.Lock()

OUTCOME_MESSAGES = {
    "paid": "Оплата подтверждена. Заказ передан в обработку.",
    "manual_review": (
        "Платёж получен, но резерв товара уже истёк. "
        "Заказ передан администратору на ручную проверку. "
        "Повторно оплачивать заказ не нужно."
    ),
    "duplicate": "Этот платёж уже был учтён. Повторная обработка не требуется.",
}


def payment_outcome_message(outcome: str) -> str:
    return OUTCOME_MESSAGES.get(outcome, "Платёж получен.")


@dataclass(frozen=True)
class ClaimedPaymentEvent:
    id: UUID
    external_id: str
    attempts: int
    payload: dict[str, Any]


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _spool_path() -> Path:
    return Path(settings.payment_spool_path)


def _append_spool_line_sync(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _read_spool_lines_sync(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_spool_lines_sync(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not lines:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


async def _insert_event_once(external_id: str, payload: dict[str, Any]) -> None:
    async with AsyncSessionFactory() as session:
        existing = await session.scalar(
            select(PaymentEvent.id).where(PaymentEvent.external_id == external_id)
        )
        if existing is not None:
            return
        session.add(
            PaymentEvent(
                source="telegram",
                external_id=external_id,
                status="pending",
                payload=payload,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()


async def enqueue_payment_event(
    *, external_id: str, payload: dict[str, Any]
) -> str:
    """Persist a payment event before processing it.

    Returns "stored" when the database accepted the event and "spooled" when
    the event went to the local append-only spool after database failures.
    """
    line = json.dumps(
        {"external_id": external_id, "payload": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            await _insert_event_once(external_id, payload)
            return "stored"
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                await asyncio.sleep(0.2 * (2**attempt))

    try:
        async with _SPOOL_LOCK:
            await asyncio.to_thread(_append_spool_line_sync, _spool_path(), line)
    except Exception as spool_exc:
        raise RuntimeError(
            f"Payment event could not be stored in the database or the local spool: {spool_exc}"
        ) from last_error
    logger.error(
        "Payment event %s was written to the local spool after database failures: %s",
        external_id,
        last_error,
    )
    return "spooled"


async def drain_payment_spool() -> int:
    async with _SPOOL_LOCK:
        path = _spool_path()
        lines = await asyncio.to_thread(_read_spool_lines_sync, path)
        if not lines:
            return 0

        remaining: list[str] = []
        stored = 0
        for line in lines:
            try:
                entry = json.loads(line)
                external_id = str(entry["external_id"])
                payload = entry["payload"]
                if not isinstance(payload, dict):
                    raise TypeError("payload must be a JSON object")
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                logger.error("Dropping invalid payment spool line: %s", exc)
                continue
            try:
                await _insert_event_once(external_id, payload)
                stored += 1
            except Exception as exc:
                logger.warning(
                    "Could not drain payment spool entry %s: %s", external_id, exc
                )
                remaining.append(line)

        await asyncio.to_thread(_write_spool_lines_sync, path, remaining)
        return stored


async def requeue_stale_payment_events(*, now: datetime | None = None) -> int:
    current = _as_utc(now or datetime.now(UTC))
    cutoff = current - timedelta(seconds=settings.payment_worker_stale_seconds)
    async with AsyncSessionFactory() as session:
        async with session.begin():
            result = await session.execute(
                update(PaymentEvent)
                .where(
                    PaymentEvent.status == "processing",
                    PaymentEvent.updated_at < cutoff,
                )
                .values(
                    status="pending",
                    available_at=current,
                    last_error="Worker interrupted while processing the event",
                )
                .returning(PaymentEvent.id)
            )
            return len(list(result.scalars().all()))


async def claim_next_payment_event(
    *, now: datetime | None = None
) -> ClaimedPaymentEvent | None:
    current = _as_utc(now or datetime.now(UTC))
    async with AsyncSessionFactory() as session:
        async with session.begin():
            result = await session.execute(
                select(PaymentEvent)
                .where(
                    PaymentEvent.status == "pending",
                    PaymentEvent.available_at <= current,
                )
                .order_by(
                    PaymentEvent.available_at,
                    PaymentEvent.created_at,
                    PaymentEvent.id,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            event = result.scalar_one_or_none()
            if event is None:
                return None
            event.status = "processing"
            event.attempts += 1
            return ClaimedPaymentEvent(
                id=event.id,
                external_id=event.external_id,
                attempts=event.attempts,
                payload=dict(event.payload),
            )


async def _mark_event_processed(event_id: UUID, outcome: str) -> None:
    async with AsyncSessionFactory() as session:
        async with session.begin():
            event = await session.get(PaymentEvent, event_id, with_for_update=True)
            if event is None:
                return
            event.status = "processed"
            event.processed_at = datetime.now(UTC)
            event.last_error = None
            event.payload = {**event.payload, "outcome": outcome}


async def _mark_event_failure(
    event_id: UUID, error: Exception, *, attempts: int
) -> bool:
    current = datetime.now(UTC)
    failed_permanently = isinstance(error, PaymentError) or (
        attempts >= settings.payment_worker_max_attempts
    )
    delay = 0
    if not failed_permanently:
        delay = min(300, 2 ** max(0, attempts - 1))

    async with AsyncSessionFactory() as session:
        async with session.begin():
            event = await session.get(PaymentEvent, event_id, with_for_update=True)
            if event is None:
                return failed_permanently
            event.status = "failed" if failed_permanently else "pending"
            event.available_at = current + timedelta(seconds=delay)
            event.last_error = f"{type(error).__name__}: {error}"[:1000]
    return failed_permanently


async def _notify_user(bot: Bot | None, chat_id: object, text: str) -> None:
    if bot is None or not isinstance(chat_id, int):
        return
    try:
        await bot.send_message(chat_id, text)
    except Exception:
        logger.exception("Could not notify Telegram chat %s about payment outcome", chat_id)


async def process_claimed_payment_event(
    event: ClaimedPaymentEvent, bot: Bot | None = None
) -> str:
    payload = event.payload
    chat_id = payload.get("chat_id")
    try:
        payment_id = UUID(str(payload["payment_id"]))
        telegram_user_id = int(payload["telegram_user_id"])
        currency = str(payload["currency"])
        total_amount = int(payload["total_amount"])
        telegram_charge_id = str(payload["telegram_charge_id"])
        raw_provider_charge_id = payload.get("provider_charge_id")
        provider_charge_id = (
            str(raw_provider_charge_id) if raw_provider_charge_id is not None else None
        )
        async with AsyncSessionFactory() as session:
            outcome = await record_successful_telegram_payment(
                session,
                payment_id=payment_id,
                telegram_user_id=telegram_user_id,
                currency=currency,
                total_amount=total_amount,
                telegram_charge_id=telegram_charge_id,
                provider_charge_id=provider_charge_id,
            )
    except Exception as exc:
        failed = await _mark_event_failure(
            event.id, exc, attempts=event.attempts
        )
        if failed:
            logger.critical(
                "Payment event %s failed permanently after %s attempt(s): %s",
                event.external_id,
                event.attempts,
                exc,
                exc_info=True,
            )
            return "failed"
        logger.warning(
            "Payment event %s attempt %s failed; scheduled for retry: %s",
            event.external_id,
            event.attempts,
            exc,
            exc_info=True,
        )
        return "pending"

    await _mark_event_processed(event.id, outcome)
    await _notify_user(bot, chat_id, payment_outcome_message(outcome))
    return "processed"


async def process_due_payment_events(
    bot: Bot | None = None, *, limit: int | None = None
) -> int:
    await drain_payment_spool()
    await requeue_stale_payment_events()
    batch_size = limit or settings.payment_worker_batch_size
    handled = 0
    for _ in range(batch_size):
        event = await claim_next_payment_event()
        if event is None:
            break
        await process_claimed_payment_event(event, bot)
        handled += 1
    return handled


async def run_payment_event_worker(bot: Bot | None = None) -> None:
    while True:
        try:
            handled = await process_due_payment_events(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Payment event worker loop failed")
            handled = 0
        if handled == 0:
            await asyncio.sleep(settings.payment_worker_interval_seconds)


async def reset_payment_event_for_retry(
    session: AsyncSession, event_id: UUID
) -> PaymentEvent | None:
    event = await session.get(PaymentEvent, event_id, with_for_update=True)
    if event is None:
        return None
    event.status = "pending"
    event.attempts = 0
    event.available_at = datetime.now(UTC)
    event.last_error = None
    event.processed_at = None
    return event
