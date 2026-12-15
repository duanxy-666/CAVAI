"""Keep the original engineering request available to the review and its tools."""

from __future__ import annotations


def source_requirements(goal):
    """Keep the complete request together, including references across lines."""
    return {"R001": {"id": "R001", "text": goal}} if goal.strip() else {}


def coverage(work):
    if not work.requirements:
        return {}
    linked = {key for finding in work.findings.values()
              for key in finding.get("requirement_ids", [])}
    return {
        "source_count": len(work.requirements),
        "linked_source_ids": sorted(work.requirements.keys() & linked),
        "unlinked_source_ids": sorted(work.requirements.keys() - linked),
    }
