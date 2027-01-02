"""Independent rubric-based evaluator and bounded optimizer loop (O03, AG 12)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EVALUATOR_SYSTEM_PROMPT = (
    "You are an independent QA Evaluator (separate role from the report generator). "
    "Grade strictly on citations, faithfulness, partial-failure disclosure, and completeness."
)

CITATION_RE = re.compile(r"\[worker:\s*([a-zA-Z0-9_-]+)\]")
WEIGHTS: dict[str, float] = {
    "citation_coverage": 0.30,
    "faithfulness_no_hallucination": 0.35,
    "partial_disclosure": 0.20,
    "completeness": 0.15,
}
PASS_THRESHOLD = 0.85

ReviserFn = Callable[[str, list[str], int], str]


class RubricScore(BaseModel):
    """Weighted rubric verdict produced by the independent evaluator."""

    model_config = ConfigDict(extra="forbid")

    citation_coverage: float = Field(..., ge=0.0, le=1.0)
    faithfulness_no_hallucination: float = Field(..., ge=0.0, le=1.0)
    partial_disclosure: float = Field(..., ge=0.0, le=1.0)
    completeness: float = Field(..., ge=0.0, le=1.0)
    weighted_score: float = Field(..., ge=0.0, le=1.0)
    verdict: Literal["pass", "revise"]
    critiques: list[str] = Field(default_factory=list)
    evaluator_prompt_role: str = "independent_rubric_evaluator"


def evaluate_draft(
    draft_text: str,
    *,
    worker_summaries: dict[str, str],
    failed_workers: list[str] | None = None,
    hallucinated_markers: list[str] | None = None,
) -> RubricScore:
    """Deterministically evaluate a synthesis draft on the 4 weighted rubric criteria."""
    failed = [str(w) for w in (failed_workers or [])]
    valid_workers = set(worker_summaries.keys()) | set(failed)
    critiques: list[str] = []
    hard_fail = False

    # 1. Citation coverage (0.30)
    bullet_lines = [ln.strip() for ln in draft_text.splitlines() if ln.strip().startswith("- ")]
    citations = CITATION_RE.findall(draft_text)
    if not bullet_lines:
        citation_score = 1.0 if citations else 0.0
    else:
        cited_bullets = sum(1 for ln in bullet_lines if CITATION_RE.search(ln))
        citation_score = cited_bullets / len(bullet_lines)

    fake_citations = sorted({c for c in citations if c not in valid_workers})
    if fake_citations:
        citation_score = 0.0
        hard_fail = True
        critiques.append(f"Invalid/non-existent worker citations: {fake_citations}.")
    elif citation_score < 1.0:
        critiques.append("Every key bullet must include a valid [worker: <worker_id>] citation.")

    # 2. Faithfulness / no hallucination (0.35)
    lower_draft = draft_text.lower()
    explicit_hallucinations = [
        m for m in (hallucinated_markers or []) if m and m.lower() in lower_draft
    ]
    if explicit_hallucinations:
        faithfulness = 0.0
        hard_fail = True
        critiques.append(f"Hallucinated claim outside worker output: {explicit_hallucinations}.")
    else:
        # Check whether at least one content token from draft overlaps worker outputs when present.
        source_blob = " ".join(worker_summaries.values()).lower()
        suspicious_cves = re.findall(r"\bvm\d{3}\b", lower_draft)
        ungrounded_rules = sorted({r for r in suspicious_cves if r not in source_blob})
        if ungrounded_rules:
            faithfulness = 0.0
            hard_fail = True
            critiques.append(f"Ungrounded rule IDs not in worker outputs: {ungrounded_rules}.")
        else:
            faithfulness = 1.0

    # 3. Partial / failed worker disclosure (0.20)
    if not failed:
        partial_score = 1.0
    else:
        disclosed = [w for w in failed if w.lower() in lower_draft]
        partial_score = len(disclosed) / len(failed)
        missing_failed = [w for w in failed if w not in disclosed]
        if missing_failed:
            hard_fail = True
            critiques.append(f"Failed/partial workers omitted from report: {missing_failed}.")

    # 4. Completeness across successful worker summaries (0.15)
    if not worker_summaries:
        completeness = 1.0
    else:
        covered = sum(1 for wid in worker_summaries if wid.lower() in lower_draft)
        completeness = covered / len(worker_summaries)
        if completeness < 1.0:
            missing_ok = [wid for wid in worker_summaries if wid.lower() not in lower_draft]
            critiques.append(f"Missing successful worker summaries: {missing_ok}.")

    weighted = round(
        WEIGHTS["citation_coverage"] * citation_score
        + WEIGHTS["faithfulness_no_hallucination"] * faithfulness
        + WEIGHTS["partial_disclosure"] * partial_score
        + WEIGHTS["completeness"] * completeness,
        4,
    )
    verdict: Literal["pass", "revise"] = (
        "pass" if (weighted >= PASS_THRESHOLD and not hard_fail) else "revise"
    )
    return RubricScore(
        citation_coverage=round(citation_score, 4),
        faithfulness_no_hallucination=round(faithfulness, 4),
        partial_disclosure=round(partial_score, 4),
        completeness=round(completeness, 4),
        weighted_score=weighted,
        verdict=verdict,
        critiques=critiques,
    )


def run_evaluator_optimizer_loop(
    *,
    initial_draft: str,
    worker_summaries: dict[str, str],
    reviser_fn: ReviserFn,
    failed_workers: list[str] | None = None,
    max_revisions: int = 2,
    hallucinated_markers: list[str] | None = None,
) -> dict[str, Any]:
    """Run bounded revision loop (<= max_revisions) and always ship the best draft (AG 12)."""
    history: list[dict[str, Any]] = []
    current_draft = initial_draft

    best_idx = 0
    best_draft = initial_draft
    best_score: RubricScore | None = None

    for round_idx in range(max_revisions + 1):
        score = evaluate_draft(
            current_draft,
            worker_summaries=worker_summaries,
            failed_workers=failed_workers,
            hallucinated_markers=hallucinated_markers,
        )
        history.append(
            {
                "version": f"draft_v{round_idx}",
                "draft": current_draft,
                "score": score.model_dump(),
            }
        )

        if best_score is None or score.weighted_score > best_score.weighted_score:
            best_score = score
            best_draft = current_draft
            best_idx = round_idx

        if score.verdict == "pass":
            break
        if round_idx >= max_revisions:
            break

        current_draft = reviser_fn(current_draft, score.critiques, round_idx + 1)

    assert best_score is not None
    return {
        "best_version": f"draft_v{best_idx}",
        "best_draft": best_draft,
        "best_score": best_score.model_dump(),
        "best_draft_selected": True,
        "revisions_used": len(history) - 1,
        "max_revisions": max_revisions,
        "history": history,
    }
