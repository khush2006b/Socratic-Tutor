"""End-to-end API behaviour with a fake model and the in-memory store."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from app import config
from app.main import app
from app.routers import dashboard, sessions
from app.services import llm, session_manager

client = TestClient(app)

PROBLEM = {
    "id": 1, "leetcodeId": 1, "title": "Two Sum", "difficulty": "Easy",
    "statement": "Find two numbers.", "patterns": ["Hash Map"],
}
ALICE = {"X-Student-Id": "alice"}
BOB = {"X-Student-Id": "bob"}


def fake_model(monkeypatch, *, reply, drift_once=False):
    """Replace Gemini. Tutor calls stream; utility calls (grounding, drift) return JSON."""
    drift = {"pending": drift_once}
    prompts = []
    replies = iter([reply, "Corrected reply. [CALIBRATION: reasoning_weak]"])

    def build(model, key, *, max_tokens, json_mode, streaming):
        if streaming:
            return Recording(messages=iter([AIMessage(content=next(replies))]))
        return Utility(messages=iter([AIMessage(content="{}")]))

    class Recording(GenericFakeChatModel):
        async def ainvoke(self, messages, *a, **k):
            prompts.append(messages)
            return await super().ainvoke(messages, *a, **k)

    class Utility(GenericFakeChatModel):
        async def ainvoke(self, messages, *a, **k):
            text = str(messages[-1].content)
            if "factual consistency checker" in text:
                found = '["wrong complexity"]' if drift["pending"] else "[]"
                drift["pending"] = False
                return AIMessage(content=found)
            return AIMessage(content=json.dumps({"core_concepts": ["Hash Map"]}))

    monkeypatch.setattr(llm, "_build_client", build)
    return prompts


def post_message(headers, session_id=None, **extra):
    body = {"sessionId": session_id, "problem": PROBLEM,
            "messages": [{"role": "student", "content": "hash map?"}], **extra}
    response = client.post("/api/tutor/stream", json=body, headers=headers)
    events = [json.loads(line[6:]) for line in response.text.split("\n\n") if line.startswith("data: ")]
    return response, events


def visible_text(events):
    """What the student ends up seeing, applying the stream protocol like the UI does."""
    text = ""
    for event in events:
        if event["type"] == "chunk":
            text += event["content"]
        elif event["type"] == "reset":
            text = ""
        elif event["type"] == "final":
            text = event["content"]
    return text


def test_stream_hides_tags_and_reports_them(monkeypatch):
    fake_model(monkeypatch, reply="Why a hash map? [MISCONCEPTION: x][CALIBRATION: reasoning_weak]")
    _, events = post_message(ALICE)

    chunks = "".join(e["content"] for e in events if e["type"] == "chunk")
    assert "Why a hash map?" in chunks and "[" not in chunks
    assert visible_text(events) == "Why a hash map?"
    assert next(e for e in events if e["type"] == "tags")["misconceptions"] == ["x"]
    assert events[-1]["type"] == "done" and events[-1]["sessionId"]
    # student message is stored before the tutor reply
    assert [m["role"] for m in session_manager._messages] == ["student", "tutor"]


def test_drift_correction_replaces_instead_of_appending(monkeypatch):
    fake_model(monkeypatch, reply="This is O(1). Sure?", drift_once=True)
    _, events = post_message(ALICE)
    assert "reset" in [e["type"] for e in events]
    assert visible_text(events) == "Corrected reply."


def test_execution_results_reach_the_tutor_prompt(monkeypatch):
    prompts = fake_model(monkeypatch, reply="Trace it.")
    post_message(ALICE, lastRun={
        "passed": 1, "total": 2,
        "failures": [{"input": "nums = [3,3]", "expected": "[0,1]", "actual": "null"}],
    })
    system = prompts[0][0].content
    assert "1/2 passed" in system and "nums = [3,3]" in system


def test_students_cannot_touch_each_others_sessions(monkeypatch):
    fake_model(monkeypatch, reply="Q?")
    _, events = post_message(ALICE)
    session_id = events[-1]["sessionId"]

    assert post_message(BOB, session_id)[0].status_code == 404
    response = client.post(f"/api/sessions/{session_id}/reflect", json={}, headers=BOB)
    assert response.status_code == 404


@pytest.mark.parametrize("reply, solved", [("Done! [PROBLEM_SOLVED]", True), ("Keep going?", False)])
def test_only_confirmed_solves_count_and_reflection_is_idempotent(monkeypatch, reply, solved):
    logged = []

    async def record(**kwargs):
        logged.append(kwargs["solved"])

    async def noop(**kwargs):
        return None

    monkeypatch.setattr(sessions, "log_solved_problem", record)
    for name in ("generate_session_notes", "evaluate_reflection_quality", "rebuild_student_profile"):
        monkeypatch.setattr(sessions, name, noop)

    fake_model(monkeypatch, reply=reply)
    _, events = post_message(ALICE)
    url = f"/api/sessions/{events[-1]['sessionId']}/reflect"

    assert client.post(url, json={}, headers=ALICE).status_code == 200
    assert client.post(url, json={}, headers=ALICE).status_code == 200
    assert logged == [solved]


def test_auth_is_required_once_supabase_is_configured(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://abc.supabase.co")
    config.get_settings.cache_clear()
    for path in ("/api/execute", "/api/problems/from-number", "/api/hints", "/api/tutor/stream"):
        assert client.post(path, json={}, headers=ALICE).status_code == 401, path


def test_code_execution_is_off_in_production_by_default(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("EXECUTION_BACKEND", "local")
    assert config.Settings().code_execution_enabled is False
    monkeypatch.setenv("ENABLE_CODE_EXECUTION", "true")
    assert config.Settings().code_execution_enabled is True


def test_execute_endpoints_and_rate_limit():
    ok = client.post("/api/execute", json={"code": "print(1)"}, headers=ALICE)
    assert ok.json()["stdout"] == "1"
    tests = client.post("/api/execute/tests", headers=ALICE, json={
        "code": "def f(x):\n    return x * 2\n",
        "examples": [{"input": "x = 2", "output": "4"}],
    })
    assert tests.json()["passed"] == 1
    codes = [client.post("/api/execute", json={"code": ""}, headers=ALICE).status_code for _ in range(30)]
    assert codes[-1] == 429


@pytest.mark.parametrize("failure, expected_calls", [
    ("429 RESOURCE_EXHAUSTED", [("m1", "test-key-1"), ("m1", "test-key-2")]),
    ("404 NOT_FOUND model", [("m1", "test-key-1"), ("m2", "test-key-1")]),
    ("503 Service Unavailable: high demand", [("m1", "test-key-1"), ("m2", "test-key-1")]),
    ("504 DEADLINE_EXCEEDED", [("m1", "test-key-1"), ("m2", "test-key-1")]),
])
def test_llm_rotates_keys_and_falls_back(monkeypatch, failure, expected_calls):
    monkeypatch.setenv("GEMINI_MODEL", "m1")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "m2")
    config.get_settings.cache_clear()
    calls = []

    class Client:
        def __init__(self, model, key, **_):
            calls.append((model, key))

        async def ainvoke(self, messages):
            if len(calls) == 1:
                raise RuntimeError(failure)
            return AIMessage(content=[{"type": "text", "text": "ok"}])

    monkeypatch.setattr(llm, "_build_client", Client)
    assert asyncio.run(llm.generate_text("hi")) == "ok"
    assert calls == expected_calls


def test_llm_skips_an_unavailable_model_for_a_while(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "m1")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "m2")
    config.get_settings.cache_clear()
    calls = []

    class Client:
        def __init__(self, model, key, **_):
            self.model = model
            calls.append(model)

        async def ainvoke(self, messages):
            if self.model == "m1":
                raise RuntimeError("503 Service Unavailable")
            return AIMessage(content="ok")

    monkeypatch.setattr(llm, "_build_client", Client)
    asyncio.run(llm.generate_text("a"))
    asyncio.run(llm.generate_text("b"))
    assert calls == ["m1", "m2", "m2"]


def test_llm_does_not_retry_unrelated_errors(monkeypatch):
    class Client:
        def __init__(self, *a, **k):
            pass

        async def ainvoke(self, messages):
            raise RuntimeError("failed to generate content: invalid argument")

    monkeypatch.setattr(llm, "_build_client", Client)
    with pytest.raises(RuntimeError, match="invalid argument"):
        asyncio.run(llm.generate_text("hi"))


def test_streak_does_not_bridge_gaps():
    today = datetime.now(timezone.utc)
    rows = lambda *ago: [{"solved_at": (today - timedelta(days=d)).isoformat()} for d in ago]
    streak = lambda *ago: dashboard._compute_streak_and_heatmap(rows(*ago))[0]

    assert streak(0, 2, 3)["current"] == 1
    assert streak(1, 2)["current"] == 2
    assert streak(2, 3)["current"] == 0
    assert streak(0, 2, 3)["max"] == 2
