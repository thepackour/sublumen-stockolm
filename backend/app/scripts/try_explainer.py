"""Write the last day's summary and push texts again, without storing or sending them.

    python -m app.scripts.try_explainer --times 3
"""
import argparse

from sqlalchemy import func, select

from app.container import container
from app.core.database import SessionLocal
from app.schemas.trading import HubDecision
from app.services.explainer_agent import weights
from app.services.stock_names import stock_names


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--times", type=int, default=3)
    args = parser.parse_args()
    with SessionLocal() as db:
        rows = db.scalars(select(HubDecision).where(
            HubDecision.decision_date == select(func.max(HubDecision.decision_date)).scalar_subquery()
        )).all()
        names = stock_names(db, (row.symbol for row in rows))
    if not rows:
        print("허브 판단이 아직 없습니다.")
        return
    print(rows[0].decision_date, "반영비", weights(rows))
    for _ in range(args.times):
        text, by_ai = container.explainer_agent.summarize(rows, names)
        print("\n[AI]" if by_ai else "\n[기본 문장]", text)
    for row in [r for r in rows if r.source == "AI"][:2]:
        print("\n알림 예시", names.get(row.symbol, row.symbol), "|",
              container.explainer_agent.push_text(row, names.get(row.symbol, row.symbol)))


if __name__ == "__main__":
    main()
