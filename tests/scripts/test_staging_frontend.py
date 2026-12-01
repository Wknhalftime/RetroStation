"""The staging stack's frontend can reach its API (artist model phase 4.2 PR 2, the staging port;
readiness fix 4; 0b's S11).

0b's locked ``test_staging.py`` still holds: two processes, S10's guards, the API on 8020. Beside
those, the API's environment now carries ``CORS_ORIGINS``: the dev frontend's two origins and
the staging frontend's (``http://localhost:5174``, ``http://127.0.0.1:5174``). The staging
frontend runs outside ``staging.py``, which starts only its two processes, so ``up`` prints the
command that starts it: ``npm run dev -- --port 5174`` with ``VITE_API_BASE`` at
``http://127.0.0.1:8020``.

The frontend reads that base once, in ``frontend/src/api/base.ts`` (``base.test.ts``); the task
poll and the socket use it too, so no other source file names the dev API's address.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.scripts.gate_world import load_tool

ROOT = Path(__file__).resolve().parents[2]
COPY = "postgresql://retrostation:secret@localhost:5432/retrostation_bench_gate_feat_x"
API = ["-m", "backend.run_server"]

pytestmark = pytest.mark.usefixtures("process_env")


class _Process:
    def __init__(self, pid: int) -> None:
        self.pid = pid


@pytest.fixture(scope="module")
def staging() -> Any:
    return load_tool("staging")


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch, staging: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def popen(args: Any, **kwargs: Any) -> _Process:
        calls.append({"args": [str(a) for a in args], "env": dict(kwargs["env"])})
        return _Process(42000 + len(calls))

    monkeypatch.setattr(staging.subprocess, "Popen", popen)
    return calls


def _api(started: list[dict[str, Any]]) -> dict[str, Any]:
    [api] = [
        p for p in started if any(p["args"][i : i + len(API)] == API for i in range(len(p["args"])))
    ]
    return api


def test_the_api_answers_the_staging_frontend(
    staging: Any, started: list[dict[str, Any]], tmp_path: Path
) -> None:
    assert staging.main(["up", "--dsn", COPY, "--state", str(tmp_path / "staging.json")]) == 0

    origins = [o.strip() for o in _api(started)["env"]["CORS_ORIGINS"].split(",")]
    assert origins == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
    ]
    assert len(started) == 2


def test_up_says_how_to_start_the_staging_frontend(
    staging: Any,
    started: list[dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The words, not one shell's syntax: Lance runs PowerShell
    (``$env:VITE_API_BASE="..."``)."""
    staging.main(["up", "--dsn", COPY, "--state", str(tmp_path / "staging.json")])

    printed = capsys.readouterr().out
    for words in ("VITE_API_BASE", "http://127.0.0.1:8020", "npm run dev -- --port 5174"):
        assert words in printed, words


def test_only_the_base_names_the_dev_api() -> None:
    """The task poll (``api/tasks.ts``) and the socket (``hooks/useWebSocket.ts``) take the
    base too, so staging's frontend reaches its own API everywhere."""
    src = ROOT / "frontend" / "src"
    naming = sorted(
        path.relative_to(src).as_posix()
        for path in [*src.rglob("*.ts"), *src.rglob("*.tsx")]
        if not path.name.endswith((".test.ts", ".test.tsx"))
        and path.name != "base.ts"
        and "127.0.0.1:8010" in path.read_text(encoding="utf-8")
    )

    assert naming == []
