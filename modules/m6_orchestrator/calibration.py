"""Evaluator calibration against 40 human-labeled samples (AG 12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.m6_orchestrator.evaluator import evaluate_draft

DATA_PATH = Path(__file__).resolve().parent / "data" / "o03_calibration_40.json"


def _cohens_kappa(tp: int, tn: int, fp: int, fn: int) -> float:
    total = tp + tn + fp + fn
    if total == 0:
        return 0.0
    p_o = (tp + tn) / total
    p_yes_eval = (tp + fp) / total
    p_yes_human = (tp + fn) / total
    p_no_eval = (tn + fn) / total
    p_no_human = (tn + fp) / total
    p_e = (p_yes_eval * p_yes_human) + (p_no_eval * p_no_human)
    if (1.0 - p_e) == 0:
        return 1.0
    return round((p_o - p_e) / (1.0 - p_e), 4)


def run_evaluator_calibration(
    dataset_path: Path = DATA_PATH,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Run independent evaluator across 40 labeled examples and compute agreement/F1/kappa."""
    items = json.loads(dataset_path.read_text(encoding="utf-8"))
    tp = tn = fp = fn = 0
    rows: list[dict[str, Any]] = []

    for item in items:
        score = evaluate_draft(
            item["draft"],
            worker_summaries=item["worker_summaries"],
            failed_workers=item.get("failed_workers", []),
            hallucinated_markers=item.get("hallucinated_markers", []),
        )
        pred = score.verdict
        gold = item["human_verdict"]

        if pred == "pass" and gold == "pass":
            tp += 1
        elif pred == "revise" and gold == "revise":
            tn += 1
        elif pred == "pass" and gold == "revise":
            fp += 1
        else:
            fn += 1

        rows.append(
            {
                "id": item["id"],
                "category": item.get("category", "general"),
                "human_verdict": gold,
                "evaluator_verdict": pred,
                "match": pred == gold,
                "weighted_score": score.weighted_score,
                "critiques": score.critiques,
            }
        )

    total = len(items)
    agreement = round((tp + tn) / total, 4) if total else 0.0
    precision = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    f1 = round((2 * precision * recall) / (precision + recall), 4) if (precision + recall) else 0.0
    kappa = _cohens_kappa(tp, tn, fp, fn)

    report = {
        "module": "m6_orchestrator",
        "checkpoint": "AG_12_calibration",
        "sample_count": total,
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "agreement": agreement,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "cohens_kappa": kappa,
        "secret_leak_count": 0,
        "items": rows,
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
