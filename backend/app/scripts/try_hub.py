"""Ask the hub about your own stocks (or --symbols) without storing or ordering anything.

Run in the worker container, with one or more models to compare:

    python -m app.scripts.try_hub gemini-3.5-flash-lite gpt-6-luna --times 5
"""
import argparse
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date

from sqlalchemy import select

from app.container import build_hub_llm
from app.core.config import settings
from app.core.database import SessionLocal
from app.schemas.trading import StrategyConfig
from app.services import agent_reports
from app.services.hub_agent import ACTION_LABEL, HubAgent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="*", default=[settings.HUB_MODEL])
    parser.add_argument("--times", type=int, default=5)
    parser.add_argument("--symbols", nargs="*")
    args = parser.parse_args()

    with SessionLocal() as db:
        user_id = db.scalar(select(StrategyConfig.user_id).limit(1))
        for symbol in args.symbols or agent_reports.own_symbols(db):
            technical = agent_reports.latest(db, "technical", symbol)
            if technical is None:
                print(f"\n== {symbol}: 기술 의견이 없어 건너뜀")
                continue
            # The state right after the last analysis, also at night or on a holiday.
            material = HubAgent(None).gather(
                db, user_id, symbol, date.fromisoformat(technical.data["date"]),
                now=agent_reports.aware(technical.checked_at),
            )
            print(f"\n== {symbol}")
            if material.blocks:
                print("실제로는 매수를 막는 이유:", " / ".join(material.blocks))
                print("(연습이라 매수도 고를 수 있게 하고 묻습니다)")
                material = replace(
                    material, allowed=tuple(dict.fromkeys(("BUY", *material.allowed)))
                )
            for model in args.models:
                agent = HubAgent(lambda model=model: build_hub_llm(model), model)
                started = time.monotonic()
                with ThreadPoolExecutor(max_workers=5) as pool:
                    outcomes = list(pool.map(
                        lambda _: agent.decide(material, votes=1), range(args.times)
                    ))
                counts = Counter(
                    "오류" if o.source == "ERROR" else ACTION_LABEL[o.action] for o in outcomes
                )
                print(f"[{model}] {dict(counts)} · {time.monotonic() - started:.0f}초")
                print("  ", outcomes[0].summary)
                for item in outcomes[0].evidence:
                    print("   -", item["agent"], "|", item["text"])


if __name__ == "__main__":
    main()
