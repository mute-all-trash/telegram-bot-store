import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage

from app.bot.handlers import router as catalog_router
from app.bot.payment_handlers import router as payment_router
from app.core.config import settings
from app.services.payment_events import run_payment_event_worker
from app.worker import run_worker


async def main() -> None:
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is required when the bot service is enabled.")
    if settings.bot_mode.lower() != "polling":
        raise RuntimeError(
            "BOT_MODE currently supports only 'polling'. Webhook mode is not implemented yet."
        )

    logging.basicConfig(level=settings.log_level.upper())
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    storage = RedisStorage.from_url(settings.redis_url)
    dispatcher = Dispatcher(storage=storage)
    dispatcher.include_router(catalog_router)
    dispatcher.include_router(payment_router)

    payment_worker = asyncio.create_task(run_payment_event_worker(bot))
    reservation_worker = asyncio.create_task(run_worker())
    try:
        # Keep queued updates on restart so successful_payment events are not discarded.
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(bot)
    finally:
        for task in (payment_worker, reservation_worker):
            task.cancel()
        for task in (payment_worker, reservation_worker):
            with suppress(asyncio.CancelledError):
                await task
        await bot.session.close()
        await storage.close()


if __name__ == "__main__":
    asyncio.run(main())
