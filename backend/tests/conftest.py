"""
Tests run fully offline: no .env file, no database, no real model calls.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Never let a developer's real credentials into a test run
for name in list(os.environ):
    if name.startswith(("GEMINI_", "SUPABASE_")) or name in ("APP_ENV", "ENABLE_CODE_EXECUTION"):
        del os.environ[name]

from app import config  # noqa: E402

config.Settings.model_config["env_file"] = None
os.environ["GEMINI_API_KEY_1"] = "test-key-1"
os.environ["GEMINI_API_KEY_2"] = "test-key-2"

import pytest  # noqa: E402

from app.services import llm, ratelimit, session_manager  # noqa: E402


@pytest.fixture(autouse=True)
def clean_state():
    config.get_settings.cache_clear()
    ratelimit.reset()
    session_manager._sessions.clear()
    session_manager._messages.clear()
    llm._key_index = 0
    llm._cooling.clear()
    yield
    config.get_settings.cache_clear()
