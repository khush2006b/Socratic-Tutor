"""
graph/tutor_graph.py
LangGraph StateGraph for the Socratic tutoring pipeline.

Graph topology:
  START → build_context → generate_response → parse_tags → check_grounding_drift
                                                                    │
                                                        ┌───────────┴───────────┐
                                                        ▼                       ▼
                                              regenerate_corrected        persist_data → END
                                                        │
                                                        ▼
                                                   parse_tags_retry → check_grounding_drift
                                                        (max 1 retry — then persist anyway)

Streaming:
  The router calls graph.astream_events(state, version="v2") and
  forwards "on_chat_model_stream" events to the SSE response.
  All other nodes run silently in the background.
"""

import logging
from langgraph.graph import StateGraph, START, END

from .state import TutorState
from .nodes import (
    build_context,
    generate_response,
    parse_tags_node,
    check_grounding_drift,
    should_regenerate,
    regenerate_corrected,
    persist_data,
)

logger = logging.getLogger(__name__)

# ── Build and compile the graph ───────────────────────────────────

def _build_tutor_graph():
    g = StateGraph(TutorState)

    g.add_node("build_context",          build_context)
    g.add_node("generate_response",      generate_response)
    g.add_node("parse_tags",             parse_tags_node)
    g.add_node("check_grounding_drift",  check_grounding_drift)
    g.add_node("regenerate_corrected",   regenerate_corrected)
    g.add_node("parse_tags_retry",       parse_tags_node)     # reuse same fn for re-parse
    g.add_node("persist_data",           persist_data)

    # Linear flow until drift check
    g.add_edge(START,                    "build_context")
    g.add_edge("build_context",          "generate_response")
    g.add_edge("generate_response",      "parse_tags")
    g.add_edge("parse_tags",             "check_grounding_drift")

    # Conditional branch: drift detected → regenerate, else → persist
    g.add_conditional_edges(
        "check_grounding_drift",
        should_regenerate,
        {
            "regenerate_corrected": "regenerate_corrected",
            "persist_data":         "persist_data",
        },
    )

    # After regeneration: re-parse tags on the corrected response, then re-check drift
    # (second check will skip since drift_retry_count >= 1 → routes straight to persist)
    g.add_edge("regenerate_corrected",   "parse_tags_retry")
    g.add_edge("parse_tags_retry",       "check_grounding_drift")

    g.add_edge("persist_data",           END)

    compiled = g.compile()
    logger.info(
        "Tutor graph compiled — nodes: build_context → generate_response → "
        "parse_tags → check_grounding_drift → [regenerate_corrected?] → persist_data"
    )
    return compiled


# Singleton — compiled once at import time
tutor_graph = _build_tutor_graph()
