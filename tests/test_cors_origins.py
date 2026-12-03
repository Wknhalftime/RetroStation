"""The API's CORS origins are a setting (artist model phase 4.2 PR 2, the staging port; readiness
fix 4).

``Settings.cors_origins`` holds the frontend origins the API answers: by default the dev
frontend's two (``http://localhost:5173`` and ``http://127.0.0.1:5173``, as ``main.py``
allowed before), and from ``CORS_ORIGINS`` a comma-separated list, so ``staging.py`` can add
the staging frontend's (port 5174). ``main.py``'s CORS middleware allows exactly that list.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.config import Settings

ROOT = Path(__file__).resolve().parents[1]
DEV = ["http://localhost:5173", "http://127.0.0.1:5173"]
STAGING = ["http://localhost:5174", "http://127.0.0.1:5174"]


def test_the_default_is_the_dev_frontend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORS_ORIGINS", raising=False)

    assert Settings(_env_file=None).cors_origins == DEV  # type: ignore[call-arg]


def test_cors_origins_is_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", " http://localhost:5174, http://127.0.0.1:5174 ")

    assert Settings(_env_file=None).cors_origins == STAGING  # type: ignore[call-arg]


_PRINT_ORIGINS = (
    "import json\n"
    "from starlette.middleware.cors import CORSMiddleware\n"
    "from backend.main import app\n"
    "[m] = [m for m in app.user_middleware if m.cls is CORSMiddleware]\n"
    "print(json.dumps(m.kwargs['allow_origins']))\n"
)


@pytest.mark.slow
def test_the_app_allows_the_setting_s_origins() -> None:
    """In a fresh process, because the app adds its middleware when it is imported."""
    env = {**os.environ, "CORS_ORIGINS": ",".join(STAGING), "STREAM_ENABLED": "false"}

    done = subprocess.run(
        [sys.executable, "-c", _PRINT_ORIGINS],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == STAGING
