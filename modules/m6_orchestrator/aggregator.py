"""Evidence-cited aggregation for Module 6 (O03, AG 11)."""

from __future__ import annotations

from typing import Any


def synthesize_worker_outputs(
    incident_id: str,
    worker_results: list[dict[str, Any]],
    failed_workers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Synthesize compact worker summaries with mandatory [worker: <id>] citations."""
    failed = failed_workers or []
    lines = [f"Incident Report: {incident_id}", ""]
    cited_workers: list[str] = []

    for res in worker_results:
        if res.get("status") != "ok":
            continue
        wid = str(res["worker_id"])
        summary = str(res.get("summary", "")).strip()
        if not summary:
            continue
        lines.append(f"- [worker: {wid}] {summary}")
        cited_workers.append(wid)

    if failed:
        lines.append("")
        lines.append("Partial / Failed Workers:")
        for fw in failed:
            wid = str(fw.get("worker_id", "unknown"))
            err = str(fw.get("error") or fw.get("status") or "failed")
            lines.append(f"- [worker: {wid}] FAILED: {err}")

    status = "partial" if (failed and cited_workers) else ("failed" if (failed and not cited_workers) else "completed")
    return {
        "incident_id": incident_id,
        "status": status,
        "cited_workers": cited_workers,
        "failed_worker_ids": [str(fw.get("worker_id", "")) for fw in failed],
        "text": "\n".join(lines).strip(),
    }
