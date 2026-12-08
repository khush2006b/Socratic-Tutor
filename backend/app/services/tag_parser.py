"""
services/tag_parser.py
Parses structured tags from Gemini tutor responses.

Tags are probabilistic pedagogical suggestions embedded by the LLM.
They are NOT authoritative state — backend validates before acting on them.

Supported tags:
  [MISCONCEPTION: description]
  [MASTERY: pattern → level]
  [TRIGGER_VISUALIZATION: type]
  [PREREQUISITE_GAP: concept]
  [WAIT: seconds]          — pedagogical think-time (timed countdown)
  [PROBLEM_SOLVED]

Voice-mode dialogue tags (interpreted by frontend speech engine):
  [PAUSE:N]                — N seconds of deliberate silence
  [WAIT]                   — stop speaking, wait for student to respond (no countdown)
"""

import re
import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ── Tag scanning ──────────────────────────────────────────────────
# A regex like \[TAG: (.+?)\] stops at the first "]", which truncates any
# description mentioning code such as nums[i]. We match brackets instead.

_TAG_NAMES = (
    "MISCONCEPTION", "MASTERY", "TRIGGER_VISUALIZATION", "PREREQUISITE_GAP",
    "WAIT", "PAUSE", "PROBLEM_SOLVED", "CALIBRATION",
)
_MAX_TAG_LENGTH = 600

_TEXT, _PARTIAL, _TAG = "text", "partial", "tag"


@dataclass
class _Tag:
    name: str      # upper-case tag name
    value: str     # text after the colon ("" for bare tags)
    end: int       # index just past the closing bracket


def _scan(text: str, start: int) -> tuple[str, Optional[_Tag]]:
    """Classify the "[" at text[start] as plain text, a partial tag, or a full tag."""
    head = text[start + 1:start + 1 + 24].upper()
    name = next((n for n in _TAG_NAMES if head.startswith(n)), None)
    if name is None:
        return (_PARTIAL, None) if any(n.startswith(head) for n in _TAG_NAMES) else (_TEXT, None)

    after = start + 1 + len(name)
    if after >= len(text):
        return _PARTIAL, None
    if text[after] not in ":] ":
        return _TEXT, None

    depth = 0
    for i in range(start, min(len(text), start + _MAX_TAG_LENGTH)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                body = text[after:i].strip()
                if body and not body.startswith(":"):
                    return _TEXT, None
                return _TAG, _Tag(name, body[1:].strip(), i + 1)
    return (_PARTIAL, None) if len(text) - start < _MAX_TAG_LENGTH else (_TEXT, None)


def _is_voice_tag(tag: _Tag) -> bool:
    return tag.name == "PAUSE" or (tag.name == "WAIT" and not tag.value)


class StreamTagFilter:
    """
    Removes internal tags from a token stream before the student sees it.
    Voice tags ([PAUSE:N], bare [WAIT]) are kept in voice mode, where the
    frontend speech engine interprets them.
    """

    def __init__(self, keep_voice_tags: bool = False):
        self.keep_voice_tags = keep_voice_tags
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        """Add a chunk and return the text that is now safe to display."""
        text = self._buffer + chunk
        out: list[str] = []
        pos = 0
        while True:
            bracket = text.find("[", pos)
            if bracket == -1:
                out.append(text[pos:])
                self._buffer = ""
                break
            out.append(text[pos:bracket])
            kind, tag = _scan(text, bracket)
            if kind == _PARTIAL:
                self._buffer = text[bracket:]
                break
            if kind == _TEXT:
                out.append("[")
                pos = bracket + 1
                continue
            if self.keep_voice_tags and _is_voice_tag(tag):
                out.append(text[bracket:tag.end])
            pos = tag.end
        return "".join(out)

    def flush(self) -> str:
        """End of stream: release held text, dropping an unterminated tag."""
        held, self._buffer = self._buffer, ""
        if any(held[1:].upper().startswith(n) for n in _TAG_NAMES):
            return ""
        return held

    def reset(self) -> None:
        self._buffer = ""


def _iter_tags(text: str):
    """Yield (start, tag) for every complete tag in the text."""
    pos = 0
    while (bracket := text.find("[", pos)) != -1:
        kind, tag = _scan(text, bracket)
        if kind == _TAG:
            yield bracket, tag
            pos = tag.end
        else:
            pos = bracket + 1


VALID_MASTERY_LEVELS = {"recognition", "application", "generalisation"}
VALID_VIZ_TYPES = {
    "sliding_window", "bfs", "dfs", "two_pointers",
    "stack", "recursion", "trie",
}
VALID_CALIBRATION_TYPES = {
    "reasoning_strong", "reasoning_weak", "transfer_shown",
    "self_corrected", "frustration_detected", "disagreement_detected",
    "confusion_detected", "edge_case_awareness", "misconception_persistent",
}


@dataclass
class ParsedTags:
    misconceptions:    list[str]  = field(default_factory=list)
    mastery_events:    list[dict] = field(default_factory=list)   # [{pattern, level}]
    visualizations:    list[str]  = field(default_factory=list)
    prerequisite_gaps: list[str]  = field(default_factory=list)
    calibration_signals: list[str] = field(default_factory=list)  # ["reasoning_strong", ...]
    wait_seconds:      Optional[int] = None
    problem_solved:    bool       = False   # True when [PROBLEM_SOLVED] tag emitted
    clean_text:        str        = ""      # response with tags stripped


def parse_tags(text: str) -> ParsedTags:
    """
    Extract all structured tags from a Gemini response.
    Returns ParsedTags with extracted data and the cleaned text.
    """
    result = ParsedTags()
    clean: list[str] = []
    last = 0

    for start, tag in _iter_tags(text):
        name, value = tag.name, tag.value

        if name == "MISCONCEPTION" and value:
            result.misconceptions.append(value)
        elif name == "MASTERY":
            parts = value.replace("->", "→").rsplit("→", 1)
            if len(parts) == 2:
                pattern, level = parts[0].strip(), parts[1].strip().lower()
                if pattern and level in VALID_MASTERY_LEVELS:
                    result.mastery_events.append({"pattern": pattern, "level": level})
        elif name == "TRIGGER_VISUALIZATION" and value.lower() in VALID_VIZ_TYPES:
            result.visualizations.append(value.lower())
        elif name == "PREREQUISITE_GAP" and value:
            result.prerequisite_gaps.append(value)
        elif name == "WAIT" and value.isdigit() and result.wait_seconds is None:
            result.wait_seconds = int(value)
        elif name == "PROBLEM_SOLVED":
            result.problem_solved = True
        elif name == "CALIBRATION":
            cal_type = value.lower().replace(" ", "_")
            if cal_type in VALID_CALIBRATION_TYPES:
                result.calibration_signals.append(cal_type)

        # Voice tags stay in clean_text: the speech engine needs them.
        if not _is_voice_tag(tag):
            clean.append(text[last:start])
            last = tag.end

    clean.append(text[last:])
    result.clean_text = "".join(clean).strip()

    if any([
        result.misconceptions, result.mastery_events,
        result.visualizations, result.prerequisite_gaps,
        result.calibration_signals, result.problem_solved,
    ]):
        logger.info(
            "Tags parsed — misconceptions=%d, mastery=%d, viz=%d, calibration=%s, solved=%s",
            len(result.misconceptions),
            len(result.mastery_events),
            len(result.visualizations),
            result.calibration_signals,
            result.problem_solved,
        )

    return result


_VOICE_TAG_RE = re.compile(r"\[PAUSE:\s*\d+\]|\[WAIT\]", re.IGNORECASE)


def strip_voice_tags(text: str) -> str:
    """
    Remove voice dialogue tags ([PAUSE:N], bare [WAIT]) from text.
    Used before saving tutor messages to DB so text-mode chat stays clean.
    Does NOT strip pedagogical tags like [WAIT: 10] (with seconds) —
    those are handled by parse_tags.
    """
    result = _VOICE_TAG_RE.sub("", text)
    # Collapse any resulting double-spaces or leading/trailing whitespace
    result = re.sub(r'  +', ' ', result).strip()
    return result
