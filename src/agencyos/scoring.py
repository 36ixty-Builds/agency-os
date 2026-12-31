"""Transparent lead scoring rules shared by research and discovery workflows."""

from __future__ import annotations

from typing import Any


def score_lead(lead: dict[str, Any]) -> tuple[int, str, list[str]]:
    """Return a 0-100 score, temperature and human-readable scoring signals."""
    score = 0
    signals: list[str] = []
    status = str(lead.get("website_status") or "UNKNOWN").upper()

    website_points = {
        "NO_WEBSITE": (40, "No business website found"),
        "BROKEN": (35, "Website appears unavailable or broken"),
        "WEAK": (25, "Website needs improvement"),
        "OK": (0, "Website appears to be present"),
        "UNKNOWN": (8, "Website has not yet been checked"),
    }
    points, reason = website_points.get(status, (0, "Website status is unknown"))
    score += points
    if points:
        signals.append(reason)

    if lead.get("email"):
        score += 20
        signals.append("Public contact email available")
    if lead.get("phone"):
        score += 10
        signals.append("Phone contact available")
    if lead.get("company"):
        score += 5
        signals.append("Business name/company identified")
    if lead.get("category"):
        score += 5
        signals.append("Business category identified")
    if lead.get("city") and lead.get("country"):
        score += 5
        signals.append("Location is complete")

    score = min(score, 100)
    temperature = "HOT" if score >= 70 else "WARM" if score >= 45 else "LOW"
    return score, temperature, signals
