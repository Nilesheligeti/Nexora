"""Hybrid deterministic-first intent classifier with optional LLM fallback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Awaitable, Callable

_GREETING_RE = re.compile(r"^\s*(hi|hello|hey|good\s+(morning|afternoon|evening)|thanks|thank\s+you)\b[!.,\s]*$", re.I)
_CLARIFY_RE = re.compile(r"^\s*(help|what\??|huh\??|it|this|that|do it|fix it|explain it)\s*[?.!]*\s*$", re.I)
_MATH_EXPR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([+\-*/^]|percent\s+of)\s*(\d+(?:\.\d+)?)", re.I)
_MATH_WORDS = ("calculate", "compute", "sum of", "multiply", "divide", "percent of", "percentage", "average of")
_RESEARCH_WORDS = (
    "search", "find", "lookup", "document", "policy", "report", "source",
    "evidence", "cite", "research", "latest", "compare", "difference between",
    "summary", "summarize", "regulations", "compliance",
)
_ANALYSIS_WORDS = ("analyze", "analyse", "compare", "contrast", "evaluate", "pros and cons", "impact", "risk", "breakdown")
_MULTI_STEP_CUES = (" and ", " also ", " then ", "compare ", " vs ", " versus ", "both ")


@dataclass(frozen=True)
class IntentResult:
    intent: str
    confidence: float
    reason: str
    needs_parallel: bool = False
    requires_verification: bool = False


class IntentClassifier:
    """Deterministic-first classifier; accepts an optional async LLM callback for low-signal queries."""

    def __init__(self, llm_classifier: Callable[[str], Awaitable[IntentResult | None]] | None = None) -> None:
        self.llm_classifier = llm_classifier

    async def classify(self, query: str) -> IntentResult:
        text = (query or "").strip()
        lower = text.lower()

        if not text or len(text) < 3 or _CLARIFY_RE.match(text):
            return IntentResult(
                intent="clarify",
                confidence=0.95,
                reason="Query is too short or ambiguous to route safely.",
            )

        if _GREETING_RE.match(text):
            return IntentResult(
                intent="greeting",
                confidence=0.97,
                reason="Greeting or pleasantry detected.",
            )

        has_math = bool(_MATH_EXPR_RE.search(text)) or any(w in lower for w in _MATH_WORDS)
        has_research = any(w in lower for w in _RESEARCH_WORDS)
        has_analysis = any(w in lower for w in _ANALYSIS_WORDS)
        has_multi_cue = any(cue in lower for cue in _MULTI_STEP_CUES)

        if has_math and (has_research or has_analysis):
            return IntentResult(
                intent="multi_step",
                confidence=0.93,
                reason="Combined quantitative calculation and research/analysis request.",
                needs_parallel=True,
                requires_verification=True,
            )
        if has_research and has_analysis and has_multi_cue:
            return IntentResult(
                intent="multi_step",
                confidence=0.90,
                reason="Multi-step research and comparative analysis task.",
                needs_parallel=True,
                requires_verification=True,
            )
        if has_math:
            return IntentResult(
                intent="math",
                confidence=0.96,
                reason="Arithmetic or percentage calculation detected.",
                requires_verification=True,
            )
        if has_analysis:
            return IntentResult(
                intent="analysis",
                confidence=0.88,
                reason="Analytical / comparison keywords detected.",
                requires_verification=True,
            )
        if has_research:
            return IntentResult(
                intent="research",
                confidence=0.88,
                reason="Information retrieval / document research keywords detected.",
                requires_verification=True,
            )

        if self.llm_classifier is not None:
            llm_result = await self.llm_classifier(text)
            if llm_result is not None and llm_result.confidence >= 0.70:
                return llm_result

        return IntentResult(
            intent="general",
            confidence=0.60,
            reason="Default general assistant route (low keyword signal).",
        )
