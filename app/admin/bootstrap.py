import asyncio

from sqlalchemy import select, text

from app.core.config import settings
from app.db.models import AdminUser
from app.db.session import AsyncSessionFactory
from app.security.admin_auth import hash_password


async def main() -> None:
    email = settings.admin_bootstrap_email.strip().lower()
    password = settings.admin_bootstrap_password
    full_name = settings.admin_bootstrap_name.strip()

    if not email or not password:
        raise SystemExit(
            "Set ADMIN_BOOTSTRAP_EMAIL and ADMIN_BOOTSTRAP_PASSWORD in .env before running."
        )
    if len(password) < 12:
        raise SystemExit("ADMIN_BOOTSTRAP_PASSWORD must contain at least 12 characters.")

    async with AsyncSessionFactory() as session:
        async with session.begin():
            # Serialize concurrent bootstrap attempts across processes/hosts.
            await session.execute(text("SELECT pg_advisory_xact_lock(7423019884201)"))
            owner_result = await session.execute(
                select(AdminUser.id).where(AdminUser.role == "owner").limit(1)
            )
            if owner_result.scalar_one_or_none() is not None:
                raise SystemExit("An owner account already exists; bootstrap is disabled.")
            existing_result = await session.execute(
                select(AdminUser.id).where(AdminUser.email == email)
            )
            if existing_result.scalar_one_or_none() is not None:
                raise SystemExit("An administrator with this email already exists.")

            session.add(
                AdminUser(
                    email=email,
                    password_hash=hash_password(password),
                    full_name=full_name or "Store Owner",
                    role="owner",
                    is_active=True,
                )
            )

    print(f"Owner account created for {email}. Remove bootstrap credentials from .env now.")


if __name__ == "__main__":
    asyncio.run(main())
