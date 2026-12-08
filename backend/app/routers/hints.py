"""
routers/hints.py
Hint generation endpoint powered by LangGraph.

POST /api/hints
  → Runs hint_graph (build_hint_prompt → generate_hint_response)
  → Returns { level, label, content }
"""

import logging
from fastapi import APIRouter, Depends, HTTPException

from ..middleware.auth import AuthUser
from ..services.ratelimit import rate_limit
from ..models.tutor import HintRequest, HintResponse
from ..graph.hint_graph import hint_graph

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/hints", tags=["hints"])

HINT_LEVEL_LABELS = {
    0: ("conceptual",  "Conceptual"),
    1: ("directional", "Directional"),
    2: ("structural",  "Structural"),
    3: ("code",        "Code-Level"),
}


@router.post("", response_model=HintResponse)
async def get_hint(
    request: HintRequest,
    auth: AuthUser = Depends(rate_limit("hints", 15)),
):
    """
    Generate a contextual Socratic hint at the requested level.
    Powered by the LangGraph hint pipeline.
    """
    idx = request.next_hint_index
    logger.info("Hint requested: level=%d, problem=%s", idx, request.problem.title if request.problem else "none")

    try:
        state = {
            "hint_index": idx,
            "problem":    request.problem.model_dump() if request.problem else None,
            "code":       request.code,
            "prompt":     "",
            "hint_content": "",
        }

        result = await hint_graph.ainvoke(state)
        content = result.get("hint_content", "")

        if not content:
            raise ValueError("Empty hint response from Gemini")

        level_key, label = HINT_LEVEL_LABELS.get(idx, ("conceptual", "Conceptual"))
        return HintResponse(level=level_key, label=label, content=content)

    except Exception as exc:
        logger.exception("Hint generation failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not generate a hint. Please try again.")
