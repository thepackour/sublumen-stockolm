from sqlalchemy.orm import Session

from app.schemas.trading import AuditLog


def record(db: Session, actor: str, action: str, target: str | None = None, **detail):
    """Add an audit row to the current transaction (the caller commits)."""
    db.add(AuditLog(actor=actor, action=action, target=target, detail=detail))
