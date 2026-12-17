import asyncio
import logging

from app.db.session import AsyncSessionFactory
from app.services.orders import expire_inventory_reservations

logger = logging.getLogger(__name__)


async def run_worker() -> None:
    logging.basicConfig(level="INFO")
    while True:
        try:
            async with AsyncSessionFactory() as session:
                released = await expire_inventory_reservations(session)
            if released:
                logger.info("Released %s expired inventory reservations", released)
        except Exception:
            logger.exception("Reservation cleanup failed")
        await asyncio.sleep(30)


if __name__ == "__main__":
    asyncio.run(run_worker())
