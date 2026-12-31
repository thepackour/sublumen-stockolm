"""Order proposals, approvals and the account (roadmap stage 2).

The API never talks to the broker: approving only changes the status, and
the worker sends the order after re-checking it.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.trading import AccountSnapshot, Fill, Order, Position
from app.schemas.user import User
from app.services import agent_reports, order_service
from app.services.stock_names import stock_names

router = APIRouter(prefix="/api/v1", tags=["Orders"])

OPEN = ("PROPOSED", "APPROVED", "SUBMITTING", "SUBMITTED", "UNKNOWN")


def order_dict(
    order: Order, opinions: list[dict] | None = None, name: str | None = None
) -> dict:
    return {
        "id": order.id,
        "signal_id": order.signal_id,
        "hub_decision_id": order.hub_decision_id,
        "account_type": order.account_type,
        "symbol": order.symbol,
        "name": name,
        "side": order.side,
        "order_type": order.order_type,
        "quantity": order.quantity,
        "estimated_price": order.estimated_price,
        "estimated_amount": round(order.quantity * (order.estimated_price or 0)),
        "status": order.status,
        "is_auto": bool(order.is_auto),
        "is_stop_loss": order.is_stop_loss,
        "reason": order.reason,
        "veto_reason": order.veto_reason,
        "risk_checks": order.risk_checks or [],
        "expires_at": order.expires_at,
        "approved_at": order.approved_at,
        "submitted_at": order.submitted_at,
        "broker_order_id": order.broker_order_id,
        "filled_quantity": order.filled_quantity or 0,
        "average_fill_price": order.average_fill_price,
        "error_message": order.error_message,
        "created_at": order.created_at,
        "opinions": opinions or [],
    }


def _own_order(db: Session, user: User, order_id: int) -> Order:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise ProjectException(ErrorCode.ORDER404_1)
    return order


@router.get("/orders")
def list_orders(
    scope: str = Query(default="all", pattern="^(open|all)$"),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = select(Order).where(Order.user_id == user.id).order_by(Order.id.desc()).limit(limit)
    if scope == "open":
        query = query.where(Order.status.in_(OPEN))
    orders = db.scalars(query).all()
    opinions = agent_reports.opinions_at(db, [(o.symbol, o.created_at) for o in orders])
    names = stock_names(db, (o.symbol for o in orders))
    return [
        order_dict(order, found, names.get(order.symbol)) for order, found in zip(orders, opinions)
    ]


@router.get("/orders/{order_id}")
def get_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = _own_order(db, user, order_id)
    fills = db.scalars(select(Fill).where(Fill.order_id == order.id).order_by(Fill.id)).all()
    return {
        **order_dict(order),
        "fills": [
            {"quantity": f.quantity, "price": f.price, "filled_at": f.filled_at} for f in fills
        ],
    }


@router.post("/orders/{order_id}/approve")
def approve_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = _own_order(db, user, order_id)
    return order_dict(order_service.approve(db, user.id, order))


@router.post("/orders/{order_id}/reject")
def reject_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = _own_order(db, user, order_id)
    return order_dict(order_service.reject(db, user.id, order))


def position_dict(position: Position, name: str | None) -> dict:
    cost = position.average_price * position.quantity
    profit = position.profit_loss
    return {
        "symbol": position.symbol,
        "name": name,
        "quantity": position.quantity,
        "average_price": position.average_price,
        "current_price": position.current_price,
        "profit_loss": profit,
        # 0.1 = 10% above what was paid.
        "profit_rate": profit / cost if profit is not None and cost > 0 else None,
    }


@router.get("/account")
def get_account(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Balance as last read by the worker (it syncs every 10 minutes in market hours)."""
    snapshot = db.get(AccountSnapshot, order_service.ACCOUNT)
    positions = db.scalars(
        select(Position).where(
            Position.account_type == order_service.ACCOUNT, Position.quantity > 0
        ).order_by(Position.symbol)
    ).all()
    if snapshot is None:
        return {"connected": False, "account_type": order_service.ACCOUNT, "positions": []}
    names = stock_names(db, [p.symbol for p in positions])
    return {
        "connected": True,
        "account_type": snapshot.account_type,
        "cash": snapshot.cash,
        "settled_cash": snapshot.settled_cash,
        "stock_value": snapshot.stock_value,
        "total_value": snapshot.total_value,
        "profit_loss": snapshot.profit_loss,
        "asset_change": snapshot.asset_change,
        "synced_at": order_service.aware(snapshot.synced_at),
        "positions": [position_dict(p, names.get(p.symbol) or p.name) for p in positions],
    }
