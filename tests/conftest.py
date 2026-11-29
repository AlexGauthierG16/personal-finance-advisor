"""Shared fixtures. Every test gets its own temporary user-state file; the real
data/user_state.json must never be read or written by the test suite."""
import pytest

from backend import llm, user_state

REAL_STATE_FILE = user_state.DEFAULT_PATH


@pytest.fixture(autouse=True)
def isolated_user_state(tmp_path, monkeypatch):
    monkeypatch.setattr(user_state, "STATE_PATH", tmp_path / "memory" / "user_state.json")


@pytest.fixture(autouse=True)
def no_real_model_calls(monkeypatch):
    """No test may reach the real API: every analysis also runs the Coach, and a developer's
    .env would otherwise be used. Tests that need a model install their own fake over this."""
    import openai

    class NoRealClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("a test tried to create a real OpenAI client")

    monkeypatch.setattr(openai, "OpenAI", NoRealClient)
    monkeypatch.setattr(llm, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


@pytest.fixture(scope="session", autouse=True)
def real_state_file_is_never_touched():
    def stamp():
        return REAL_STATE_FILE.stat().st_mtime_ns if REAL_STATE_FILE.exists() else None
    before = stamp()
    yield
    assert stamp() == before, "a test touched the real data/user_state.json"
