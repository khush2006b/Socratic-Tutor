"""
services/review.py
Spaced repetition: which past problems are due to be solved again?

The schedule is derived from the attempt history on each call, so there is no
extra table to keep in sync. Each problem sits on a ladder of intervals:

  not solved, or 2+ hints  → back to the bottom (1 day)
  solved with 1 hint       → stays put, at least 3 days
  solved with no hints     → up one rung (at most once per day, so repeating a
                             problem in one sitting doesn't count as recall)
"""

from datetime import date, datetime, timezone
from typing import Optional

INTERVALS = (1, 3, 7, 21, 60)   # days


def _day(timestamp: Optional[str]) -> Optional[date]:
    try:
        parsed = datetime.fromisoformat((timestamp or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.date()


def _reason(attempt: dict) -> str:
    hints = attempt.get("hints_used") or 0
    if not attempt.get("solved"):
        return "Not solved last time"
    if hints:
        return f"Needed {hints} hint{'s' if hints > 1 else ''} last time"
    return "Solved cleanly — check it stuck"


def build_review_queue(attempts: list[dict], today: date, limit: int = 5) -> list[dict]:
    """
    attempts: solved_problems rows. Custom problems (no problem_id) are left
    out because their statement isn't stored, so they can't be reopened.
    """
    history: dict[int, list[tuple[date, dict]]] = {}
    for attempt in attempts:
        day = _day(attempt.get("solved_at"))
        if day and (attempt.get("problem_id") or 0) > 0:
            history.setdefault(attempt["problem_id"], []).append((day, attempt))

    queue = []
    for problem_id, entries in history.items():
        entries.sort(key=lambda e: e[1]["solved_at"])
        rung, previous_day = 0, None
        for day, attempt in entries:
            hints = attempt.get("hints_used") or 0
            if not attempt.get("solved") or hints >= 2:
                rung = 0
            elif hints == 1:
                rung = max(rung, 1)
            elif day != previous_day:
                rung = min(rung + 1, len(INTERVALS) - 1)
            previous_day = day

        last_day, last = entries[-1]
        overdue = (today - last_day).days - INTERVALS[rung]
        if overdue >= 0:
            queue.append({
                "id": problem_id,
                "title": last.get("problem_title") or f"Problem #{problem_id}",
                "difficulty": last.get("difficulty"),
                "pattern": last.get("pattern"),
                "days_overdue": overdue,
                "reason": _reason(last),
            })

    # Shaky problems first, then the longest overdue
    queue.sort(key=lambda q: (q["reason"].startswith("Solved"), -q["days_overdue"], q["id"]))
    return queue[:limit]
