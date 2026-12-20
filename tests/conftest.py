import pytest
from fastapi.testclient import TestClient

from app import yt
from app.main import app, clear_rate_limit_store


def _reset_shared_state(*, yt_testing: bool = True, app_testing: bool = True) -> None:
    """Limpa caches globais e ajusta as flags de teste."""
    yt.clear_info_cache()
    clear_rate_limit_store()
    yt.TESTING = yt_testing
    app.state.testing = app_testing


@pytest.fixture(autouse=True)
def _clear_antiblock_stores():
    prev_yt_testing = yt.TESTING
    prev_app_testing = getattr(app.state, "testing", False)
    _reset_shared_state()
    yield
    _reset_shared_state(yt_testing=prev_yt_testing, app_testing=prev_app_testing)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def ffmpeg_available(monkeypatch):
    monkeypatch.setattr(yt.shutil, "which", lambda name: "/usr/bin/ffmpeg")
