"""
routers/execute.py
Code execution endpoints — authenticated, rate limited, and switchable off.

POST /api/execute        → run a program with optional stdin
POST /api/execute/tests  → run a solution against the problem's examples

Isolation depends on EXECUTION_BACKEND — see services/code_runner.py.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import get_settings
from ..models.problem import ProblemExample
from ..services.code_runner import LANGUAGES, ExecutionUnavailable, run_code
from ..services.ratelimit import rate_limit
from ..services.test_runner import run_examples

logger = logging.getLogger(__name__)

# Bound concurrent child processes regardless of how many users there are
_slots = asyncio.Semaphore(4)


def _require_execution_enabled() -> None:
    if not get_settings().code_execution_enabled:
        raise HTTPException(status_code=403, detail="Code execution is disabled on this server.")


router = APIRouter(
    prefix="/api/execute",
    tags=["execute"],
    dependencies=[Depends(rate_limit("execute", 30)), Depends(_require_execution_enabled)],
)


class ExecuteRequest(BaseModel):
    code: str = Field(max_length=50_000)
    language: str = "python"
    stdin: str = Field(default="", max_length=100_000)


class ExecuteResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    language: str
    timed_out: bool = False


class TestRequest(BaseModel):
    code: str = Field(max_length=50_000)
    language: str = "python"
    examples: list[ProblemExample] = Field(max_length=20)
    statement: str = Field(default="", max_length=20_000)


async def _in_slot(fn, *args):
    async with _slots:
        try:
            return await asyncio.to_thread(fn, *args)
        except ExecutionUnavailable as exc:
            logger.error("Execution backend unavailable: %s", exc)
            raise HTTPException(status_code=503, detail="Code execution is temporarily unavailable.")
        except Exception as exc:
            logger.exception("Execution failed: %s", exc)
            raise HTTPException(status_code=500, detail="Execution failed on the server.")


@router.post("", response_model=ExecuteResponse)
async def execute_code(req: ExecuteRequest):
    if req.language not in LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported language: {req.language}. Supported: {list(LANGUAGES)}",
        )
    if not req.code.strip():
        return ExecuteResponse(stdout="", stderr="No code to execute.", exit_code=1, language=req.language)

    result = await _in_slot(run_code, req.code, req.language, req.stdin)
    return ExecuteResponse(language=req.language, **vars(result))


@router.post("/tests")
async def execute_tests(req: TestRequest):
    examples = [e.model_dump() for e in req.examples]
    return await _in_slot(run_examples, req.code, req.language, examples, req.statement)
