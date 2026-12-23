"""Shared step of the 재무 and 기술 agents: an LLM explains facts found by code.

Code computes every number and a first verdict from rules. The LLM reads only
its agent's facts and may move the verdict by one step, for example when the
rules missed how two facts fit together. Its answer is used only when it passes
the checks in ``_check``; otherwise the rule opinion stands.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from typing import Callable, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.logger import logger
from app.schemas.trading import AgentReport
from app.services.agent_reports import MAX_REASONS, VERDICT_LABEL, Opinion

MAX_SUMMARY_LENGTH = 300
STEPS = {"NEGATIVE": -1, "NEUTRAL": 0, "POSITIVE": 1}
NUMBER = re.compile(r"\d+(?:\.\d+)?")
ADVICE = re.compile(r"(사|파|매수하|매도하|팔|투자하)(세요|십시오|시길)|수익을 보장")

COMMON_RULES = """
[사실]은 코드가 계산한 값이다. 다음을 지킨다.
- [사실]에 있는 내용만 쓴다. 뉴스, 업종 상황, 알고 있는 다른 지식으로 채우지 않는다.
- 숫자를 쓸 때는 [사실]에 적힌 그대로 옮긴다. 새로 계산하거나 반올림하거나 단위를 바꾸지 않는다.
- verdict: POSITIVE(긍정), NEUTRAL(중립), NEGATIVE(주의) 중 하나. [규칙 판정]은 정해진 점수로 낸 첫 판정이다. 사실들을 함께 보아 다르게 볼 이유가 뚜렷할 때만 한 단계 바꾼다.
- summary: 금융 초보자가 이해할 쉬운 말로 2~3문장, "~예요/해요"체로 쓴다. 사실을 나열하지 말고 함께 보면 무슨 뜻인지, 좋은 점과 걱정되는 점이 엇갈리면 어느 쪽이 더 중요한지 설명한다. 사거나 팔라고 권하지 않는다.
- evidence: 판단에 가장 중요했던 사실의 번호를 중요한 순서로 1~3개 쓴다.

[규칙 판정]
{rule}

[사실]
{facts}
"""


@dataclass(frozen=True)
class Fact:
    text: str
    points: int = 0  # how the rules count it; 0 is background
    url: str | None = None


class Interpretation(BaseModel):
    verdict: Literal["POSITIVE", "NEUTRAL", "NEGATIVE"]
    summary: str = Field(description="쉬운 말로 쓴 2~3문장 해석")
    evidence: list[int] = Field(description="가장 중요한 사실 번호 1~3개")


def numbers_in(text: str) -> set[float]:
    return {float(number) for number in NUMBER.findall(text.replace(",", ""))}


def _check(output: Interpretation, facts: list[Fact], rule: Opinion, locked: bool) -> list[int]:
    """The facts the answer rests on; ValueError when it cannot be trusted."""
    summary = output.summary.strip()
    if not summary or len(summary) > MAX_SUMMARY_LENGTH:
        raise ValueError(f"해석 길이가 맞지 않습니다 ({len(summary)}자).")
    invented = numbers_in(summary) - numbers_in(" ".join(fact.text for fact in facts))
    if invented:
        raise ValueError(f"자료에 없는 숫자가 있습니다: {sorted(invented)}")
    if ADVICE.search(summary):
        raise ValueError("매매를 권하는 표현이 있습니다.")
    step = abs(STEPS[output.verdict] - STEPS[rule.verdict])
    if step > (0 if locked else 1):
        raise ValueError(f"규칙 판정 {rule.verdict}과 너무 다릅니다: {output.verdict}")
    evidence = [i for i in dict.fromkeys(output.evidence) if 0 <= i < len(facts)][:MAX_REASONS]
    if not evidence:
        raise ValueError("근거로 든 사실이 없습니다.")
    return evidence


def interpret(
        llm_factory: Callable[[], object], role: str, facts: list[Fact], rule: Opinion,
        footer: str, previous: AgentReport | None = None, locked: bool = False,
) -> Opinion:
    """``rule`` explained by the LLM, or ``rule`` itself when that fails.

    ``locked`` keeps the rule verdict, for problems no explanation may soften.
    The same facts are not sent twice: ``previous`` is reused instead.
    """
    prompt = role + COMMON_RULES.format(
        rule=f"{rule.verdict} ({VERDICT_LABEL[rule.verdict]})",
        facts=json.dumps(
            [{"id": i, "fact": fact.text} for i, fact in enumerate(facts)], ensure_ascii=False
        ),
    )
    key = hashlib.sha256(f"{settings.GEMINI_MODEL}\n{locked}\n{prompt}".encode()).hexdigest()[:16]
    if previous is not None and previous.data.get("interpretation_key") == key:
        return Opinion(
            previous.verdict, previous.confidence, previous.explanation,
            previous.basis, previous.reasons,
            # The full facts, which opinions stored by older versions lack.
            {**previous.data, **{k: v for k, v in rule.data.items() if k == "facts"}},
        )
    try:
        output = llm_factory().with_structured_output(Interpretation).invoke(prompt)
        if isinstance(output, dict):
            output = Interpretation.model_validate(output)
        if output is None:
            raise ValueError("해석 결과가 비어 있습니다.")
        evidence = _check(output, facts, rule, locked)
    except Exception:
        logger.exception("AI 해석을 쓰지 못해 규칙 의견을 사용합니다.")
        return replace(rule, data={**rule.data, "interpreted": False})
    changed = output.verdict != rule.verdict
    return replace(
        rule,
        verdict=output.verdict,
        # The rules and the LLM disagree: less sure.
        confidence=round(rule.confidence * (0.7 if changed else 1), 2),
        explanation=f"{output.summary.strip()} {footer}",
        reasons=[{"text": facts[i].text, "url": facts[i].url} for i in evidence],
        data={
            **rule.data, "interpreted": True, "interpretation_key": key,
            "rule_verdict": rule.verdict,
        },
    )
