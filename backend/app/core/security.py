from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import pyotp
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.user import User

JWT_ALGORITHM = "HS256"

_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def verify_totp(secret: str, code: str | None) -> bool:
    if not code:
        return False
    return pyotp.TOTP(secret).verify(code.strip(), valid_window=1)


def _require_secret() -> str:
    if len(settings.JWT_SECRET) < 32:
        # Refuse to issue or accept tokens signed with a missing or weak key.
        raise ProjectException(ErrorCode.AUTH500_1)
    return settings.JWT_SECRET


def create_access_token(user_id: int) -> tuple[str, int]:
    expires_in = settings.JWT_EXPIRE_MINUTES * 60
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
    }
    return jwt.encode(payload, _require_secret(), algorithm=JWT_ALGORITHM), expires_in


def decode_access_token(token: str) -> int:
    try:
        payload = jwt.decode(token, _require_secret(), algorithms=[JWT_ALGORITHM])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise ProjectException(ErrorCode.GENERAL401_1) from exc


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ProjectException(ErrorCode.GENERAL401_1)
    user_id = decode_access_token(credentials.credentials)
    user = db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise ProjectException(ErrorCode.GENERAL401_1)
    return user
