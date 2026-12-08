from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.routers import dashboard
from app.services.review import build_review_queue

TODAY = date(2026, 6, 30)


def attempt(days_ago, problem_id=1, solved=True, hints=0, today=TODAY):
    when = datetime.combine(today - timedelta(days=days_ago), datetime.min.time(), timezone.utc)
    return {
        "problem_id": problem_id, "problem_title": f"P{problem_id}", "pattern": "Hash Map",
        "difficulty": "Easy", "solved": solved, "hints_used": hints, "solved_at": when.isoformat(),
    }


def due(*attempts):
    return [q["id"] for q in build_review_queue(list(attempts), TODAY)]


def test_unsolved_or_heavily_hinted_comes_back_next_day():
    assert due(attempt(1, solved=False)) == [1]
    assert due(attempt(1, hints=3)) == [1]
    assert due(attempt(0, solved=False)) == []


def test_clean_solves_space_out():
    assert due(attempt(2)) == []
    assert due(attempt(3)) == [1]
    # second clean recall → 7 days
    assert due(attempt(9), attempt(6)) == []
    assert due(attempt(13), attempt(7)) == [1]


def test_cramming_the_same_day_does_not_climb():
    assert due(attempt(3), attempt(3), attempt(3)) == [1]


def test_failing_a_review_resets_the_ladder():
    assert due(attempt(40), attempt(30), attempt(2, solved=False)) == [1]


def test_shaky_first_then_most_overdue_and_custom_problems_skipped():
    queue = build_review_queue([
        attempt(30, problem_id=1),
        attempt(2, problem_id=2, solved=False),
        attempt(9, problem_id=3, hints=2),
        attempt(30, problem_id=0, solved=False),
    ], TODAY)
    assert [q["id"] for q in queue] == [3, 2, 1]
    assert queue[0]["reason"] == "Needed 2 hints last time"


class FakeDB:
    """Just enough of the Supabase query builder for the dashboard."""

    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        rows = self.tables.get(name, [])

        class Query:
            filters = {}

            def __init__(self):
                self.filters = {}

            def eq(self, column, value):
                self.filters[column] = value
                return self

            def execute(self):
                match = [r for r in rows if all(r.get(k, v) == v for k, v in self.filters.items())]
                return type("Result", (), {"data": match})()

            def __getattr__(self, _):      # select / order / limit / insert / update
                return lambda *a, **k: self

        return Query()


def test_dashboard_counts_only_solves_but_queues_failures(monkeypatch):
    today = datetime.now(timezone.utc).date()
    rows = [
        attempt(0, problem_id=1, today=today),
        attempt(2, problem_id=2, solved=False, today=today),
    ]
    db = FakeDB({
        "solved_problems": rows,
        "daily_recommendations": [{"problem_id": 9, "problem_title": "X", "status": "active"}],
    })
    monkeypatch.setattr(dashboard, "get_db", lambda: db)

    data = TestClient(app).get("/api/dashboard/me").json()
    assert [r["problem_id"] for r in data["solved_problems"]] == [1]
    assert data["streak"]["total_active_days"] == 1
    assert [q["id"] for q in data["review_queue"]] == [2]
