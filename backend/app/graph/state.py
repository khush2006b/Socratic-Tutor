"""
graph/state.py
Typed state shared across all LangGraph tutor nodes.
"""

from typing import TypedDict, Optional


class TutorState(TypedDict):
    # ── Input from the frontend / router ──────────────────────────
    student_id: str
    session_id: Optional[str]       # None when no problem is loaded
    problem: Optional[dict]         # serialised Problem model
    code: str
    language: str
    messages: list[dict]            # [{ role, content, timestamp }]
    hint_level_index: int
    signals: dict                   # { struggleIntensity, hintsRequested, ... }
    voice_mode: bool                # True when student is in voice conversation mode
    last_run: Optional[dict]        # most recent code run / example tests

    # ── Built during graph execution ───────────────────────────────
    student_context: str              # cross-session cognitive profile context
    context_prompt: str               # assembled by build_context
    lc_messages: list                 # LangChain message objects
    full_response: str                # complete Gemini response text
    parsed_tags: dict                 # { misconceptions, mastery_events, visualizations }
    calibration_state: dict           # CalibrationState serialized as dict
    grounding_json: dict              # structured problem knowledge (authoritative)
    student_grounding: dict           # per-session student state vs grounding
    drift_warnings: list              # grounding conflicts detected in tutor response
    drift_retry_count: int            # how many times we've regenerated due to drift (max 1)
    error: Optional[str]


class HintState(TypedDict):
    # ── Input ───────────────────────────────────────────────────
    hint_index: int
    problem: Optional[dict]
    code: str

    # ── Built ───────────────────────────────────────────────────
    prompt: str
    hint_content: str
