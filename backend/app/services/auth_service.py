from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.logger import logger
from app.core.security import create_access_token, verify_password, verify_totp
from app.schemas.trading import RiskLimit
from app.schemas.user import User
from app.services import audit


def ensure_admin_user(db: Session) -> User | None:
    """Create or update the single admin account from ADMIN_* settings."""
    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD_HASH:
        logger.warning("ADMIN_EMAIL/ADMIN_PASSWORD_HASH가 비어 있어 관리자 계정을 만들지 않습니다.")
        return None

    email = settings.ADMIN_EMAIL.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(
            name=settings.ADMIN_NAME,
            email=email,
            password_hash=settings.ADMIN_PASSWORD_HASH,
            role="admin",
        )
        db.add(user)
        db.flush()
        logger.info("관리자 계정을 만들었습니다.")
    elif user.password_hash != settings.ADMIN_PASSWORD_HASH:
        user.password_hash = settings.ADMIN_PASSWORD_HASH
        logger.info("관리자 비밀번호 해시를 환경 변수 값으로 갱신했습니다.")

    if db.scalar(select(RiskLimit).where(RiskLimit.user_id == user.id)) is None:
        db.add(RiskLimit(user_id=user.id))
    db.commit()
    return user


def login(db: Session, email: str, password: str, otp: str | None) -> dict:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or user.deleted_at is not None or not verify_password(
        password, user.password_hash
    ):
        audit.record(db, "anonymous", "login_failed", email.strip().lower())
        db.commit()
        raise ProjectException(ErrorCode.AUTH401_1)

    if settings.ADMIN_TOTP_SECRET and not verify_totp(settings.ADMIN_TOTP_SECRET, otp):
        audit.record(db, f"user:{user.id}", "login_failed_otp")
        db.commit()
        raise ProjectException(ErrorCode.AUTH401_2)

    token, expires_in = create_access_token(user.id)
    audit.record(db, f"user:{user.id}", "login")
    db.commit()
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in}
