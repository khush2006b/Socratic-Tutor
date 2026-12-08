"""
services/ratelimit.py
Per-user sliding-window rate limit for endpoints that cost money or CPU.

In-memory, so it applies per server process. Use a shared store (e.g. Redis)
if you ever run more than one worker.
"""

import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException

from ..middleware.auth import AuthUser, get_current_user_full

_WINDOW_SECONDS = 60
_hits: dict[tuple[str, str], deque] = defaultdict(deque)


def rate_limit(bucket: str, per_minute: int):
    """FastAPI dependency: authenticate, then enforce the limit. Returns the user."""

    async def dependency(auth: AuthUser = Depends(get_current_user_full)) -> AuthUser:
        now = time.monotonic()
        hits = _hits[(bucket, auth.id)]
        while hits and now - hits[0] >= _WINDOW_SECONDS:
            hits.popleft()
        if len(hits) >= per_minute:
            retry_after = int(_WINDOW_SECONDS - (now - hits[0])) + 1
            raise HTTPException(
                status_code=429,
                detail=f"Too many requests — try again in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)
        return auth

    return dependency


def reset() -> None:
    _hits.clear()
