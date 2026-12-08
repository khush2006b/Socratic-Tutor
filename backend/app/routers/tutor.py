"""
routers/tutor.py
Tutor streaming endpoint powered by LangGraph.

POST /api/tutor/stream
  1. Authenticates user via JWT → real student UUID
  2. Creates DB session (if first message)
  3. Streams LangGraph astream_events as SSE
  4. Saves tutor response + persists misconceptions/mastery tags to DB
  5. Returns X-Session-Id header for the frontend to persist

SSE event types:
  { type: "chunk",  content: "..." }       internal tags already removed
  { type: "reset" }                        discard streamed text (retry / correction)
  { type: "final",  content: "..." }       authoritative reply text
  { type: "tags",   misconceptions: [...], mastery: [...], vizTriggers: [...] }
  { type: "error",  message: "..." }
  { type: "done" }
"""

import json
import logging
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import StreamingResponse

from ..models.tutor import TutorStreamRequest
from ..middleware.auth import AuthUser
from ..services.llm import content_text
from ..services.ratelimit import rate_limit
from ..services.tag_parser import StreamTagFilter
from ..services.session_manager import (
    create_session,
    get_session,
    update_session,
    upsert_student_profile,
    mark_problem_solved,
    save_message,
    save_grounding,
    load_grounding,
)
from ..services.grounding import extract_grounding
from ..graph.tutor_graph import tutor_graph

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/tutor", tags=["tutor"])

# Only these graph nodes produce text meant for the student. Other LLM calls
# (e.g. the grounding drift check) must never reach the stream.
_REPLY_NODES = {"generate_response", "regenerate_corrected"}


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@router.post("/stream")
async def tutor_stream(
    request: TutorStreamRequest,
    background_tasks: BackgroundTasks,
    auth: AuthUser = Depends(rate_limit("tutor", 30)),
):
    """
    Stream Socratic tutor response via Server-Sent Events.
    Powered by LangGraph + Gemini 2.5 Flash.
    student_id is the authenticated Supabase user UUID.
    """
    student_id = auth.id

    logger.info(
        "Stream request — student=%s (%s), problem=%s, messages=%d",
        student_id[:8] + "…",
        auth.email or "no-email",
        request.problem.title if request.problem else "none",
        len(request.messages),
    )

    # ── Create session on first message ───────────────────────────
    session_id = request.session_id
    grounding_json = {}

    if session_id:
        existing = await get_session(session_id)
        if existing is None:
            session_id = None   # stale id (e.g. server restarted) → start fresh
        elif existing.get("student_id") != student_id:
            raise HTTPException(status_code=404, detail="Session not found")

    if not session_id and request.problem:
        session_id = await create_session(
            student_id=student_id,
            problem_id=request.problem.id if request.problem else None,
            problem_title=request.problem.title if request.problem else None,
            language=request.language,
        )
        # Create / update student profile in background (session START)
        background_tasks.add_task(
            upsert_student_profile,
            student_id    = student_id,
            email         = auth.email,
            display_name  = auth.display_name,
            problem_id    = request.problem.id if request.problem else None,
            problem_title = request.problem.title if request.problem else None,
        )

        # ── Extract problem grounding (first message only) ────────
        if request.problem:
            try:
                grounding_json = await extract_grounding(request.problem)
                await save_grounding(session_id, grounding_json)
                logger.info(
                    "Problem grounding extracted for '%s': %d concepts",
                    request.problem.title,
                    len(grounding_json.get("core_concepts", [])),
                )
            except Exception as exc:
                logger.warning("Grounding extraction failed: %s", exc)
                grounding_json = {}
    else:
        # Load existing grounding for continuing sessions
        if session_id:
            try:
                grounding_json = await load_grounding(session_id) or {}
            except Exception as exc:
                logger.debug("Grounding load failed: %s", exc)
                grounding_json = {}

    # ── Persist student message (before the reply, to keep order) ──
    if session_id and request.messages:
        last = request.messages[-1]
        if last.role == "student":
            await save_message(session_id, "student", last.content)

    # ── Update session metadata in background ──────────────────────
    if session_id:
        background_tasks.add_task(
            update_session,
            session_id,
            hints_used=max(0, request.hint_level_index + 1),
            code_edits=request.signals.code_edits,
        )

    # ── Build LangGraph initial state ──────────────────────────────
    graph_state = {
        "student_id":       student_id,
        "session_id":       session_id,
        "problem":          request.problem.model_dump() if request.problem else None,
        "code":             request.code,
        "language":         request.language,
        "messages":         [m.model_dump() for m in request.messages],
        "hint_level_index": request.hint_level_index,
        "signals":          request.signals.model_dump(by_alias=False),
        "voice_mode":       request.voice_mode,
        "last_run":         request.last_run.model_dump() if request.last_run else None,
        # Grounding (injected into every prompt)
        "grounding_json":   grounding_json,
        "student_grounding": {},
        "drift_warnings":   [],
        # Output fields (populated by graph nodes)
        "student_context":  "",
        "context_prompt":   "",
        "lc_messages":      [],
        "full_response":    "",
        "parsed_tags":      {},
        "calibration_state": {},
        "error":            None,
    }

    # ── SSE generator ──────────────────────────────────────────────
    async def event_generator():
        final_output = {}
        had_error    = False
        sent_text    = False
        tag_filter   = StreamTagFilter(keep_voice_tags=request.voice_mode)

        def error_event(message: str) -> str:
            return _sse({"type": "error", "message": message, "sessionId": session_id or ""})

        try:
            async for event in tutor_graph.astream_events(graph_state, version="v2"):
                event_type = event.get("event", "")
                from_reply = event.get("metadata", {}).get("langgraph_node") in _REPLY_NODES

                # A second model run replaces whatever the first one streamed
                if event_type == "on_chat_model_start" and from_reply:
                    tag_filter.reset()
                    if sent_text:
                        yield _sse({"type": "reset"})
                        sent_text = False

                elif event_type == "on_chat_model_stream" and from_reply:
                    chunk = event["data"].get("chunk")
                    visible = tag_filter.feed(content_text(getattr(chunk, "content", "")))
                    if visible:
                        sent_text = True
                        yield _sse({"type": "chunk", "content": visible})

                # Capture final graph output
                elif event_type == "on_chain_end" and event.get("name") == "LangGraph":
                    final_output = event["data"].get("output", {})

        except Exception as exc:
            logger.exception("Graph streaming error: %s", exc)
            yield error_event("The tutor hit an unexpected error. Please try again.")
            had_error = True

        if not had_error and final_output.get("error"):
            yield error_event(final_output["error"])

        elif not had_error and final_output:
            # Send the authoritative reply: covers non-streamed and corrected replies
            final_filter = StreamTagFilter(keep_voice_tags=request.voice_mode)
            full_response = final_output.get("full_response", "")
            reply = (final_filter.feed(full_response) + final_filter.flush()).strip()
            if reply:
                yield _sse({"type": "final", "content": reply})

            # Tags are already persisted by the graph's persist_data node
            raw_tags = final_output.get("parsed_tags", {})
            problem_solved = raw_tags.get("problem_solved", False)

            if problem_solved and session_id:
                background_tasks.add_task(
                    mark_problem_solved,
                    session_id = session_id,
                    student_id = student_id,
                )

            misconceptions = raw_tags.get("misconceptions", [])
            mastery        = raw_tags.get("mastery_events", [])
            viz_triggers   = raw_tags.get("visualizations", [])
            wait_seconds   = raw_tags.get("wait_seconds")
            if misconceptions or mastery or viz_triggers or problem_solved or wait_seconds:
                yield _sse({
                    "type":           "tags",
                    "misconceptions": misconceptions,
                    "mastery":        mastery,
                    "vizTriggers":    viz_triggers,
                    "waitSeconds":    wait_seconds,
                    "problemSolved":  problem_solved,
                })

            drift = final_output.get("drift_warnings", [])
            if drift:
                logger.info("Drift warnings survived correction: %s", drift)

        if grounding_json:
            yield _sse({"type": "grounding", "grounding": grounding_json})

        yield _sse({"type": "done", "sessionId": session_id or ""})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control":     "no-cache",
            "X-Accel-Buffering": "no",
            "Connection":        "keep-alive",
            "X-Session-Id":      session_id or "",
        },
    )
