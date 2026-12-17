import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.core.config import settings
from app.db.models import AdminUser
from app.db.session import AsyncSessionFactory

bearer_scheme = HTTPBearer(auto_error=False)
PBKDF2_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return "$".join([
        "pbkdf2_sha256",
        str(PBKDF2_ITERATIONS),
        base64.urlsafe_b64encode(salt).decode().rstrip("="),
        base64.urlsafe_b64encode(digest).decode().rstrip("="),
    ])


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def create_access_token(admin_id: UUID, token_version: int = 0) -> tuple[str, int]:
    lifetime = settings.admin_access_token_minutes * 60
    now = int(time.time())
    header = _b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64encode(
        json.dumps(
            {
                "sub": str(admin_id),
                "iat": now,
                "exp": now + lifetime,
                "typ": "admin",
                "ver": token_version,
            },
            separators=(",", ":"),
        ).encode()
    )
    unsigned = f"{header}.{payload}"
    signature = hmac.new(
        settings.admin_token_secret.encode(), unsigned.encode(), hashlib.sha256
    ).digest()
    return f"{unsigned}.{_b64encode(signature)}", lifetime


def decode_access_token(token: str) -> tuple[UUID, int]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        header = json.loads(_b64decode(header_part))
        payload = json.loads(_b64decode(payload_part))
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise ValueError("Invalid token claims")
        if header != {"alg": "HS256", "typ": "JWT"} or payload.get("typ") != "admin":
            raise ValueError("Invalid token claims")
        unsigned = f"{header_part}.{payload_part}"
        expected = hmac.new(
            settings.admin_token_secret.encode(), unsigned.encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64decode(signature_part)):
            raise ValueError("Invalid token signature")
        if int(payload["exp"]) <= int(time.time()):
            raise ValueError("Expired token")
        token_version = int(payload.get("ver", 0))
        if token_version < 0:
            raise ValueError("Invalid token version")
        return UUID(payload["sub"]), token_version
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired admin token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def get_current_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AdminUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    admin_id, token_version = decode_access_token(credentials.credentials)
    async with AsyncSessionFactory() as session:
        result = await session.execute(select(AdminUser).where(AdminUser.id == admin_id))
        admin = result.scalar_one_or_none()
    if admin is None or not admin.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin account is inactive or unavailable",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if admin.token_version != token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin session has been revoked; sign in again",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return admin


def require_roles(*roles: str) -> Callable[..., Awaitable[AdminUser]]:
    async def dependency(admin: AdminUser = Depends(get_current_admin)) -> AdminUser:
        if admin.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions",
            )
        return admin

    return dependency
