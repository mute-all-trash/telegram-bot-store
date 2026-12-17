from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AdminAuditLog, AdminLoginFailure, AdminUser
from app.db.session import get_session
from app.schemas.admin import (
    AdminLogin,
    AdminUserRead,
    PasswordChange,
    TokenResponse,
)
from app.security.admin_auth import (
    create_access_token,
    get_current_admin,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/admin/auth", tags=["admin-auth"])
_DUMMY_PASSWORD_HASH = hash_password("nonexistent-account-dummy-password")


def _retry_after_seconds(oldest: datetime, now: datetime, window_seconds: int) -> int:
    oldest_utc = oldest.replace(tzinfo=UTC) if oldest.tzinfo is None else oldest.astimezone(UTC)
    remaining = (oldest_utc + timedelta(seconds=window_seconds) - now).total_seconds()
    return max(1, int(remaining) + 1)


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: AdminLogin,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    normalized_email = payload.email.strip().lower()
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    now = datetime.now(UTC)
    window_start = now - timedelta(seconds=settings.admin_login_window_seconds)
    retry_after: int | None = None
    invalid = False
    admin: AdminUser | None = None

    async with session.begin():
        email_stats = (
            await session.execute(
                select(
                    func.count(AdminLoginFailure.id),
                    func.min(AdminLoginFailure.attempted_at),
                ).where(
                    AdminLoginFailure.email == normalized_email,
                    AdminLoginFailure.attempted_at >= window_start,
                )
            )
        ).one()
        ip_stats = (
            await session.execute(
                select(
                    func.count(AdminLoginFailure.id),
                    func.min(AdminLoginFailure.attempted_at),
                ).where(
                    AdminLoginFailure.ip_address == client_ip,
                    AdminLoginFailure.attempted_at >= window_start,
                )
            )
        ).one()

        waits: list[int] = []
        if (
            int(email_stats[0]) >= settings.admin_login_max_attempts
            and email_stats[1] is not None
        ):
            waits.append(
                _retry_after_seconds(
                    email_stats[1], now, settings.admin_login_window_seconds
                )
            )
        if (
            int(ip_stats[0]) >= settings.admin_login_ip_max_attempts
            and ip_stats[1] is not None
        ):
            waits.append(
                _retry_after_seconds(ip_stats[1], now, settings.admin_login_window_seconds)
            )

        if waits:
            retry_after = max(waits)
        else:
            result = await session.execute(
                select(AdminUser).where(AdminUser.email == normalized_email)
            )
            admin = result.scalar_one_or_none()
            stored_hash = admin.password_hash if admin is not None else _DUMMY_PASSWORD_HASH
            password_valid = verify_password(payload.password, stored_hash)
            if admin is None or not admin.is_active or not password_valid:
                session.add(
                    AdminLoginFailure(
                        email=normalized_email,
                        ip_address=client_ip,
                        attempted_at=now,
                    )
                )
                await session.execute(
                    delete(AdminLoginFailure).where(
                        AdminLoginFailure.attempted_at < window_start
                    )
                )
                invalid = True
            else:
                await session.execute(
                    delete(AdminLoginFailure).where(
                        AdminLoginFailure.email == normalized_email
                    )
                )
                session.add(
                    AdminAuditLog(
                        admin_user_id=admin.id,
                        action="admin.login_succeeded",
                        entity_type="admin_user",
                        entity_id=str(admin.id),
                        details={"ip_address": client_ip},
                    )
                )

    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    if invalid or admin is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, lifetime = create_access_token(admin.id, admin.token_version)
    return TokenResponse(
        access_token=token,
        expires_in=lifetime,
        admin=AdminUserRead.model_validate(admin),
    )


@router.post("/change-password", response_model=TokenResponse)
async def change_password(
    payload: PasswordChange,
    session: AsyncSession = Depends(get_session),
    admin: AdminUser = Depends(get_current_admin),
) -> TokenResponse:
    async with session.begin():
        user = await session.get(AdminUser, admin.id, with_for_update=True)
        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Admin account is inactive or unavailable",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not verify_password(payload.current_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect",
            )
        user.password_hash = hash_password(payload.new_password)
        user.token_version += 1
        session.add(
            AdminAuditLog(
                admin_user_id=user.id,
                action="admin_password.changed",
                entity_type="admin_user",
                entity_id=str(user.id),
                details={},
            )
        )
        await session.flush()
        token, lifetime = create_access_token(user.id, user.token_version)

    return TokenResponse(
        access_token=token,
        expires_in=lifetime,
        admin=AdminUserRead.model_validate(user),
    )


@router.get("/me", response_model=AdminUserRead)
async def current_admin(
    admin: AdminUser = Depends(get_current_admin),
) -> AdminUserRead:
    return AdminUserRead.model_validate(admin)
