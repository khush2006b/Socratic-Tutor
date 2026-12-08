"""
models/tutor.py
Request/response models for the tutor streaming endpoint.
Uses Annotated for Pydantic v2-compatible field aliases.
"""

from typing import Annotated, Optional
from pydantic import BaseModel, Field
from .problem import Problem
from .session import ObservableSignals


class ChatMessage(BaseModel):
    role: str   # "tutor" | "student"
    content: str = Field(max_length=20_000)
    timestamp: Optional[str] = None


class RunFailure(BaseModel):
    input: str = Field(default="", max_length=2_000)
    expected: str = Field(default="", max_length=2_000)
    actual: str = Field(default="", max_length=2_000)


class LastRun(BaseModel):
    """Outcome of the student's latest Run / Run tests, as reported by the client."""
    passed: int = 0
    total: int = 0
    failures: list[RunFailure] = Field(default_factory=list, max_length=10)
    error: str = Field(default="", max_length=4_000)
    stale: bool = False


class TutorStreamRequest(BaseModel):
    """
    Payload sent from the frontend to /api/tutor/stream.
    Uses Annotated aliases for Pydantic v2 compatibility.
    """
    student_id: str = Field(default="anonymous")
    session_id: Annotated[Optional[str], Field(alias="sessionId")] = None
    problem: Optional[Problem] = None
    code: str = Field(default="", max_length=50_000)
    language: str = "python"
    messages: list[ChatMessage] = Field(default_factory=list, max_length=300)
    last_run: Annotated[Optional[LastRun], Field(alias="lastRun")] = None
    hint_level_index: Annotated[int, Field(alias="hintLevelIndex")] = -1
    signals: ObservableSignals = Field(default_factory=ObservableSignals)
    voice_mode: Annotated[bool, Field(alias="voiceMode")] = False

    model_config = {"populate_by_name": True}


class HintRequest(BaseModel):
    next_hint_index: Annotated[int, Field(alias="nextHintIndex", ge=0, le=3)]
    problem: Optional[Problem] = None
    code: str = Field(default="", max_length=50_000)

    model_config = {"populate_by_name": True}


class HintResponse(BaseModel):
    level: str
    label: str
    content: str
