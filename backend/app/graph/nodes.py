"""
graph/nodes.py
All LangGraph node functions for the SocraticDS tutoring pipeline.

Node execution order:
  build_context → generate_response → parse_tags → persist_data

Session creation happens in the router (before the graph) so the
session_id is available for the X-Session-Id response header.
"""

import logging

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

from ..services import llm
from ..services.socratic_prompt import SYSTEM_PROMPT, build_context_prompt
from ..services.tag_parser import parse_tags, ParsedTags, strip_voice_tags
from ..services.session_manager import (
    save_message, persist_tags, load_calibration_state, save_calibration_state,
    load_grounding, load_student_grounding, update_student_grounding,
)
from ..services.student_context import build_student_context
from ..services.calibration import CalibrationState
from ..services.grounding import check_drift, build_student_grounding
from .state import TutorState, HintState

logger = logging.getLogger(__name__)


# ── Loop detection ────────────────────────────────────────────────

def _is_looping(messages: list[dict], threshold: int = 3) -> bool:
    """
    Check if the last N tutor messages are semantically repeating.
    Compares first 50 chars of each — if all identical starts, it's looping.
    """
    logger.info("Roles in last 8 messages: %s", [m.get("role") for m in messages[-8:]])
    tutor_msgs = [
        m["content"] for m in messages[-8:]
        if m.get("role") in ("tutor", "assistant") and m.get("content")
    ]
    if len(tutor_msgs) < threshold:
        return False
    last_n = tutor_msgs[-threshold:]
    first_words = [m[:50].strip().lower() for m in last_n]
    return len(set(first_words)) == 1  


# ── Helper: parse frontend message list into LangChain messages ───

def _build_lc_messages(
    messages: list[dict],
    context_prompt: str,
    force_direct_answer: bool = False,
) -> list:
    """
    Convert frontend message dicts to LangChain message objects.
    Context is merged into SystemMessage so it stays at highest priority
    regardless of conversation length.
    """
    override = ""
    if force_direct_answer:
        override = (
            "\n\n**⚠️ OVERRIDE — LOOP DETECTED:**\n"
            "The student has been stuck on this exact point for 3+ turns. "
            "You MUST directly state the answer in ONE sentence, "
            "then move to the NEXT concept. Do NOT rephrase the same question.\n"
        )

    # System message = base prompt + current context + override
    # This ensures context is always at highest priority position
    full_system = f"{SYSTEM_PROMPT}\n\n---\n\n{context_prompt}{override}"
    lc = [SystemMessage(content=full_system)]

    for msg in messages:
        role    = msg.get("role", "")
        content = msg.get("content", "")
        if not content:
            continue
        if role == "student":
            lc.append(HumanMessage(content=content))
        elif role in ("tutor", "assistant"):
            lc.append(AIMessage(content=content))

    # If last message isn't from student, add a nudge
    if not lc or not isinstance(lc[-1], HumanMessage):
        lc.append(HumanMessage(content="Please continue."))

    return lc


# ── Node 1: build_context ─────────────────────────────────────────

async def build_context(state: TutorState) -> dict:
    """
    Assemble the per-turn Socratic context prompt and build the
    LangChain message list that will be sent to Gemini.
    """
    from ..models.problem import Problem
    from ..models.session import ObservableSignals
    from ..models.tutor import ChatMessage

    # Deserialise problem (tolerant — map id → leetcodeId if needed)
    problem = None
    if state.get("problem"):
        try:
            prob_data = dict(state["problem"])
            if "leetcodeId" not in prob_data and "id" in prob_data:
                prob_data["leetcodeId"] = prob_data["id"]
            problem = Problem(**prob_data)
        except Exception as exc:
            logger.warning("Could not parse problem: %s", exc)

    # Deserialise signals (accept camelCase from frontend)
    sig = state.get("signals", {})
    signals = ObservableSignals(
        **{
            "struggleIntensity": sig.get("struggleIntensity", sig.get("struggle_intensity", 0)),
            "hintsRequested":    sig.get("hintsRequested",    sig.get("hints_requested", 0)),
            "codeEdits":         sig.get("codeEdits",         sig.get("code_edits", 0)),
            "voiceReasoningGiven": sig.get("voiceReasoningGiven", sig.get("voice_reasoning_given", False)),
        }
    )

    messages = [ChatMessage(**m) for m in state.get("messages", [])]

    # Load or create calibration state
    cal_dict = state.get("calibration_state") or {}
    if not cal_dict and state.get("session_id"):
        # Try loading from DB (persisted from previous turn)
        try:
            cal_dict = await load_calibration_state(state["session_id"]) or {}
        except Exception:
            cal_dict = {}
    calibration = CalibrationState.from_dict(cal_dict)

    # Update calibration from frontend signals
    calibration.update_from_frontend_signals(sig)

    # Load cross-session student profile context
    student_ctx = state.get("student_context", "")
    if not student_ctx and state.get("student_id"):
        try:
            student_ctx = await build_student_context(state["student_id"])
        except Exception as exc:
            logger.warning("Failed to build student context: %s", exc)
            student_ctx = ""

    # Load problem grounding (structured knowledge)
    grounding = state.get("grounding_json") or {}
    student_gnd = state.get("student_grounding") or {}
    if not grounding and state.get("session_id"):
        try:
            grounding = await load_grounding(state["session_id"]) or {}
        except Exception as exc:
            logger.warning("Failed to load grounding: %s", exc)
            grounding = {}
    if not student_gnd and state.get("session_id"):
        try:
            student_gnd = await load_student_grounding(state["session_id"])
        except Exception as exc:
            student_gnd = {}

    context = build_context_prompt(
        problem=problem,
        code=state.get("code", ""),
        language=state.get("language", "python"),
        messages=messages,
        hint_level_index=state.get("hint_level_index", -1),
        signals=signals,
        voice_mode=state.get("voice_mode", False),
        calibration_state=calibration,
        student_context=student_ctx,
        grounding_json=grounding if grounding else None,
        student_grounding=student_gnd if student_gnd else None,
        last_run=state.get("last_run"),
    )

    # Detect if tutor is looping (same question 3+ times)
    raw_messages = state.get("messages", [])
    looping = _is_looping(raw_messages)
    if looping:
        logger.warning("Loop detected — injecting direct-answer override")

    lc_messages = _build_lc_messages(raw_messages, context, force_direct_answer=looping)

    logger.info(
        "build_context: %d messages, %d LangChain msgs, grounding=%s, looping=%s",
        len(raw_messages), len(lc_messages), bool(grounding), looping,
    )

    return {
        "student_context": student_ctx,
        "context_prompt": context,
        "lc_messages": lc_messages,
        "calibration_state": calibration.to_dict(),
        "grounding_json": grounding,
        "student_grounding": student_gnd,
    }


# ── Node 2: generate_response ─────────────────────────────────────

_EMPTY_REPLY = (
    "Let me think about that differently. [PAUSE:1] "
    "Can you walk me through your reasoning step by step? [WAIT]"
)
_BUSY_MESSAGE = "The tutor is at its rate limit right now. Please wait a minute and try again."


async def generate_response(state: TutorState) -> dict:
    """Generate the tutor reply. Key rotation and model fallback live in services/llm."""
    try:
        text = await llm.invoke(state.get("lc_messages", []), max_tokens=8192, streaming=True)
    except llm.LLMUnavailableError as exc:
        logger.error("Tutor generation unavailable: %s", exc)
        return {"full_response": "", "error": _BUSY_MESSAGE}
    except Exception as exc:
        logger.exception("Tutor generation failed: %s", exc)
        return {"full_response": "", "error": "The tutor could not generate a reply. Please try again."}

    if not text:
        logger.warning("Empty response from model — using fallback message")
        text = _EMPTY_REPLY
    return {"full_response": text, "error": None}



# ── Node 3: parse_tags ────────────────────────────────────────────

async def parse_tags_node(state: TutorState) -> dict:
    """
    Extract structured tags from the Gemini response.
    Tags inform the frontend and are persisted to the DB.
    """
    full_response = state.get("full_response", "")
    if not full_response:
        return {"parsed_tags": {}}

    tags = parse_tags(full_response)

    # Update calibration state from LLM calibration tags
    cal_dict = dict(state.get("calibration_state") or {})
    calibration = CalibrationState.from_dict(cal_dict)
    for cal_signal in tags.calibration_signals:
        calibration.update_from_calibration_tag(cal_signal)
    if tags.calibration_signals:
        logger.info(
            "Calibration updated — mode=%s, reasoning=%.1f, frustration=%.1f, confusion=%.1f",
            calibration.dialogue_mode, calibration.reasoning_quality,
            calibration.frustration, calibration.confusion,
        )

    return {
        "parsed_tags": {
            "misconceptions":  tags.misconceptions,
            "mastery_events":  tags.mastery_events,
            "visualizations":  tags.visualizations,
            "calibration_signals": tags.calibration_signals,
            "wait_seconds":    tags.wait_seconds,
            "clean_text":      tags.clean_text,
            "problem_solved":  tags.problem_solved,
        },
        "calibration_state": calibration.to_dict(),
    }


# ── Node 4: check_grounding_drift ─────────────────────────────────

async def check_grounding_drift(state: TutorState) -> dict:
    """
    Compare the tutor's response against the grounded problem facts.
    If contradictions are found AND we haven't retried yet, returns
    drift_warnings so the graph can branch to regenerate_corrected.
    """
    full_response = state.get("full_response", "")
    grounding = state.get("grounding_json") or {}
    retry_count = state.get("drift_retry_count", 0)

    # Skip drift check if: no grounding, no response, or already retried once
    if not grounding or not full_response or retry_count >= 1:
        if retry_count >= 1:
            logger.info("Drift check skipped — already regenerated once this turn")
        return {"drift_warnings": []}

    try:
        warnings = await check_drift(full_response, grounding)
        if warnings:
            logger.warning(
                "GROUNDING DRIFT in session %s — %d contradiction(s): %s",
                state.get("session_id", "?"), len(warnings), warnings,
            )
        return {"drift_warnings": warnings}
    except Exception as exc:
        logger.debug("Drift check failed (non-critical): %s", exc)
        return {"drift_warnings": []}


def should_regenerate(state: TutorState) -> str:
    """
    Routing function: after drift check, decide whether to regenerate
    or proceed to persist. Only regenerates once per turn.
    """
    warnings = state.get("drift_warnings", [])
    retry_count = state.get("drift_retry_count", 0)

    if warnings and retry_count < 1:
        logger.info("Drift detected — routing to regenerate_corrected")
        return "regenerate_corrected"
    return "persist_data"


# ── Node 4b: regenerate_corrected ─────────────────────────────────

async def regenerate_corrected(state: TutorState) -> dict:
    """
    Re-generate the tutor response with explicit correction instructions.
    Injects the drift warnings as a system-level correction prompt so
    the model avoids the same contradictions.
    """
    lc_messages = state.get("lc_messages", [])
    drift_warnings = state.get("drift_warnings", [])
    old_response = state.get("full_response", "")

    # Build a correction prompt
    corrections = "\n".join(f"  - {w}" for w in drift_warnings)
    correction_msg = (
        f"\n\n⚠️ CRITICAL CORRECTION — Your previous response contained factual errors "
        f"that contradict the authoritative problem grounding:\n{corrections}\n\n"
        f"You MUST regenerate your response, fixing ALL the contradictions listed above. "
        f"Do NOT repeat the same errors. Refer to the GROUNDING block in the system prompt "
        f"as the single source of truth for problem facts.\n\n"
        f"Your previous (incorrect) response was:\n\"{old_response[:500]}\"\n\n"
        f"Now generate a corrected response that is factually consistent with the grounding."
    )

    # Gemini 3 rejects requests ending in a model turn, so this goes in as a user turn.
    corrected_messages = list(lc_messages) + [HumanMessage(content=correction_msg)]
    retry_count = state.get("drift_retry_count", 0) + 1

    logger.info("Regenerating response — correcting %d drift issue(s)", len(drift_warnings))

    try:
        text = await llm.invoke(corrected_messages, max_tokens=8192, streaming=True)
    except Exception as exc:
        logger.warning("Drift correction failed: %s — keeping original response", exc)
        return {"drift_retry_count": retry_count, "error": None}

    return {
        "full_response": text or old_response,
        "drift_retry_count": retry_count,
        "drift_warnings": [],
        "error": None,
    }


# ── Node 5: persist_data ──────────────────────────────────────────

async def persist_data(state: TutorState) -> dict:
    """
    Persist tutor message, extracted tags, and student grounding to Supabase.
    Always returns {} — failures are logged but never crash the graph.
    """
    session_id    = state.get("session_id")
    full_response = state.get("full_response", "")
    tags_data     = state.get("parsed_tags", {})
    problem_data  = state.get("problem")

    if not session_id or not full_response:
        return {}

    try:
        # Strip voice dialogue tags before saving — keeps text chat clean
        db_text = strip_voice_tags(tags_data.get("clean_text") or full_response)
        await save_message(session_id, "tutor", db_text)
    except Exception as exc:
        logger.warning("Failed to save tutor message: %s", exc)

    try:
        tags = ParsedTags(
            misconceptions=tags_data.get("misconceptions", []),
            mastery_events=tags_data.get("mastery_events", []),
            visualizations=tags_data.get("visualizations", []),
        )
        if tags.misconceptions or tags.mastery_events:
            await persist_tags(
                session_id=session_id,
                student_id=state["student_id"],
                problem_id=problem_data.get("id") if problem_data else None,
                pattern=(problem_data.get("patterns") or [None])[0] if problem_data else None,
                tags=tags,
            )
    except Exception as exc:
        logger.warning("Failed to persist tags: %s", exc)

    # Save calibration state to session for next turn
    cal_dict = state.get("calibration_state")
    if cal_dict and session_id:
        try:
            await save_calibration_state(session_id, cal_dict)
        except Exception as exc:
            logger.warning("Failed to save calibration state: %s", exc)

    # Update dynamic student grounding (misconceptions triggered, mastery)
    try:
        existing_sg = state.get("student_grounding") or {}
        misconceptions = tags_data.get("misconceptions", [])
        mastery_events = tags_data.get("mastery_events", [])

        if misconceptions or mastery_events:
            updated_sg = build_student_grounding(existing_sg, misconceptions, mastery_events)
            await update_student_grounding(session_id, updated_sg)
            logger.debug(
                "Student grounding updated: %d misconceptions, %d mastery",
                len(updated_sg.get("misconceptions_triggered", [])),
                len(updated_sg.get("mastered", [])),
            )
    except Exception as exc:
        logger.warning("Failed to update student grounding: %s", exc)

    return {}


# ── Hint nodes ────────────────────────────────────────────────────

HINT_LEVEL_NAMES = ["conceptual", "directional", "structural", "code-level"]


async def build_hint_prompt(state: HintState) -> dict:
    """Build the prompt for hint generation."""
    idx          = state["hint_index"]
    level_name   = HINT_LEVEL_NAMES[min(idx, 3)]
    problem_data = state.get("problem")
    code         = state.get("code", "").strip()

    problem_title = problem_data.get("title", "the problem") if problem_data else "the problem"
    pattern       = (problem_data.get("patterns") or ["general"])[0] if problem_data else "general"

    code_section = ""
    if code:
        code_section = f"\nStudent's current code:\n```\n{code[:4000]}\n```"

    prompt = (
        f"You are a Socratic DSA tutor. The student is working on **{problem_title}** "
        f"(pattern: {pattern}).{code_section}\n\n"
        f"Generate a **{level_name} hint** (level {idx + 1} of 4).\n\n"
        "Levels:\n"
        "- 1 Conceptual: a question about the underlying concept, NO code\n"
        "- 2 Directional: suggest an approach direction, NO implementation\n"
        "- 3 Structural: describe the data structure / algorithm shape\n"
        "- 4 Code-level: concrete pseudocode or a key snippet\n\n"
        "Rules: specific to this problem, NOT the full solution, max 5 sentences, use markdown.\n"
        "Respond with ONLY the hint content."
    )
    return {"prompt": prompt}


async def generate_hint_response(state: HintState) -> dict:
    """Call Gemini to generate the hint."""
    return {"hint_content": await llm.generate_text(state["prompt"])}
