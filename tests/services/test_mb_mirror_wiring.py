"""Acceptance tests: where the local MusicBrainz copy is switched on (AUD-R107).

Design: docs/superpowers/specs/2026-12-13-mb-mirror-first-lookup-design.md (draft 5).

- ``mirror_config`` reads ``MB_MIRROR_*``; with any part missing there is no mirror.
- Settings alone switch nothing on: only a ``mirror_enabled`` scope does, and only the Huey
  worker's own entry module, ``backend.tasks.worker_main``, opens one (``start_mirror`` /
  ``stop_mirror``). Outside every scope
  ``mirror_first(x) is x``, so a task's patched client is entered exactly as before.
- Inside a scope the Settings page's choice (``read_source``) is read on every wrap:
  "MusicBrainz API" gives the client itself, "Local MusicBrainz DB" the wrapper.
- The switch is a count of open scopes: the mirror is on while any scope with a config is
  open, whatever order they close in (Huey runs its hooks once per worker, so with more than one
  worker the exits can come out of order). A ``None`` scope adds nothing. A scope closes on exit
  even when it raises, so no switch outlives it.
- The connection is read-only, short-timeout, and the password shows in no repr or log.
- A refused connect maps to ``MirrorUnavailableError`` at the adapter.
- Exactly the tasks that look up by MBID wrap their client; the cache fill and the API
  process do not.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from backend.config import Settings, get_settings
from backend.domain.system import (
    MirrorUnavailableError,
    MusicBrainzSource,
    StorageUnavailableError,
)
from backend.services import mb_mirror
from backend.services.mb_mirror import MirrorConfig, PgMirrorReader, mirror_config
from backend.services.mb_mirror_first import MirrorFirstClient, mirror_enabled, mirror_first
from tests.fakes.mb_client import FakeMbClient
from tests.fakes.mb_mirror import FakeMirrorReader

REPO = Path(__file__).resolve().parents[2]
SECRET = "s3cret-Mirror-pw"
A = "00000000-0000-4000-8000-00000000000a"
MIRROR_ENV = {
    "MB_MIRROR_HOST": "127.0.0.1",
    "MB_MIRROR_PORT": "5433",
    "MB_MIRROR_DB": "musicbrainz_db",
    "MB_MIRROR_USER": "musicbrainz",
    "MB_MIRROR_PASSWORD": SECRET,
}


def local_chosen() -> MusicBrainzSource:
    """The Settings page says "Local MusicBrainz DB"."""
    return MusicBrainzSource.LOCAL_DB


def api_chosen() -> MusicBrainzSource:
    """The Settings page says "MusicBrainz API"."""
    return MusicBrainzSource.API


EMPTY_MIRROR_ENV = {"MB_MIRROR_HOST": "", "MB_MIRROR_USER": "", "MB_MIRROR_PASSWORD": ""}


def _config(**overrides: Any) -> MirrorConfig:
    fields: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 5433,
        "dbname": "musicbrainz_db",
        "user": "musicbrainz",
        "password": SECRET,
    }
    fields.update(overrides)
    return MirrorConfig(**fields)


@pytest.fixture
def mirror_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Lance's .env as it will be: every MB_MIRROR_* set."""
    for name, value in MIRROR_ENV.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def no_real_connect(monkeypatch: pytest.MonkeyPatch) -> list[MirrorConfig]:
    """Replace the real connect: record each config asked for, hand back an empty fake."""
    asked: list[MirrorConfig] = []

    def _open(config: MirrorConfig) -> FakeMirrorReader:
        asked.append(config)
        return FakeMirrorReader()

    monkeypatch.setattr(PgMirrorReader, "open", staticmethod(_open))
    return asked


# --- Settings -> config ----------------------------------------------------------------------


def test_no_mirror_settings_means_no_mirror() -> None:
    assert mirror_config(Settings(_env_file=None)) is None  # type: ignore[call-arg]


@pytest.mark.parametrize("missing", ["mb_mirror_host", "mb_mirror_user", "mb_mirror_password"])
def test_a_partial_mirror_setting_means_no_mirror(missing: str) -> None:
    fields = {
        "mb_mirror_host": "127.0.0.1",
        "mb_mirror_user": "musicbrainz",
        "mb_mirror_password": SECRET,
    }
    del fields[missing]
    assert mirror_config(Settings(_env_file=None, **fields)) is None  # type: ignore[call-arg]


@pytest.mark.parametrize("blank", ["mb_mirror_host", "mb_mirror_user", "mb_mirror_password"])
def test_an_empty_mirror_setting_counts_as_unset(blank: str) -> None:
    fields = {
        "mb_mirror_host": "127.0.0.1",
        "mb_mirror_user": "musicbrainz",
        "mb_mirror_password": SECRET,
    }
    fields[blank] = ""
    assert mirror_config(Settings(_env_file=None, **fields)) is None  # type: ignore[call-arg]


def test_full_mirror_settings_make_a_config_with_the_documented_defaults() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        mb_mirror_host="127.0.0.1",
        mb_mirror_user="musicbrainz",
        mb_mirror_password=SECRET,
    )
    assert mirror_config(settings) == _config()


def test_the_password_is_in_no_repr() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        mb_mirror_host="127.0.0.1",
        mb_mirror_user="musicbrainz",
        mb_mirror_password=SECRET,
    )
    assert SECRET not in repr(settings)
    assert SECRET not in repr(_config())
    assert SECRET not in str(_config())


# --- The connection --------------------------------------------------------------------------


def test_the_connection_is_read_only_with_a_short_timeout() -> None:
    kwargs = mb_mirror.connect_kwargs(_config())

    assert kwargs["connect_timeout"] == 3
    assert "default_transaction_read_only=on" in str(kwargs["options"])
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 5433
    assert kwargs["dbname"] == "musicbrainz_db"


@pytest.mark.slow
def test_a_refused_connect_is_a_mirror_unavailable_error_naming_no_password() -> None:
    """Nothing listens on port 1: Docker down looks like this. On Windows the connect waits out
    its 3 s timeout (measured 3.03 s, 2026-12-13), hence slow."""
    with capture_logs() as logs, pytest.raises(MirrorUnavailableError) as raised:
        PgMirrorReader.open(_config(port=1))

    assert SECRET not in str(raised.value)
    assert all(SECRET not in repr(event) for event in logs)


# --- Scopes ----------------------------------------------------------------------------------


def test_outside_every_scope_the_client_is_returned_itself() -> None:
    api = FakeMbClient()
    assert mirror_first(api) is api


def test_mirror_settings_alone_switch_nothing_on(
    mirror_env: None, no_real_connect: list[MirrorConfig]
) -> None:
    """Lance's .env with MB_MIRROR_* set: task code outside a root still gets its fake."""
    api = FakeMbClient()

    assert mirror_first(api) is api
    assert no_real_connect == []


def test_inside_a_scope_the_client_is_wrapped_and_connects_lazily(
    no_real_connect: list[MirrorConfig],
) -> None:
    api = FakeMbClient(artists={A: {"id": A, "name": "Remote"}})
    with mirror_enabled(_config(), local_chosen):
        client = mirror_first(api)
        assert isinstance(client, MirrorFirstClient)
        assert no_real_connect == []  # lazy: nothing opened yet

        client.lookup_artist(A)

    assert no_real_connect == [_config()]


def test_a_scope_with_no_config_switches_nothing_on() -> None:
    api = FakeMbClient()
    with mirror_enabled(None, local_chosen):
        assert mirror_first(api) is api


def test_a_scope_restores_the_earlier_state_on_exit(no_real_connect: list[MirrorConfig]) -> None:
    api = FakeMbClient()
    with mirror_enabled(_config(), local_chosen):
        pass
    assert mirror_first(api) is api


def test_a_raising_scope_restores_the_earlier_state(no_real_connect: list[MirrorConfig]) -> None:
    api = FakeMbClient()
    with pytest.raises(RuntimeError), mirror_enabled(_config(), local_chosen):
        raise RuntimeError("task failed")
    assert mirror_first(api) is api


def test_nested_scopes_keep_the_mirror_on_until_the_outer_one_closes(
    no_real_connect: list[MirrorConfig],
) -> None:
    api = FakeMbClient()
    with mirror_enabled(_config(), local_chosen):
        with mirror_enabled(_config(), local_chosen):
            assert isinstance(mirror_first(api), MirrorFirstClient)
        assert isinstance(mirror_first(api), MirrorFirstClient)
    assert mirror_first(api) is api


def test_a_scope_with_no_config_inside_an_open_one_changes_nothing(
    no_real_connect: list[MirrorConfig],
) -> None:
    api = FakeMbClient()
    with mirror_enabled(_config(), local_chosen):
        with mirror_enabled(None, local_chosen):
            assert isinstance(mirror_first(api), MirrorFirstClient)
        assert isinstance(mirror_first(api), MirrorFirstClient)
    assert mirror_first(api) is api


def test_overlapping_scopes_closing_out_of_order_keep_the_mirror_on_until_the_last(
    no_real_connect: list[MirrorConfig],
) -> None:
    """Two Huey workers: A starts, B starts, A stops while B still runs tasks."""
    api = FakeMbClient()
    first, second = mirror_enabled(_config(), local_chosen), mirror_enabled(_config(), local_chosen)
    first.__enter__()
    second.__enter__()

    first.__exit__(None, None, None)
    assert isinstance(mirror_first(api), MirrorFirstClient)

    second.__exit__(None, None, None)
    assert mirror_first(api) is api


def test_inside_a_scope_the_api_choice_returns_the_client_itself(
    no_real_connect: list[MirrorConfig],
) -> None:
    """Lance picked "MusicBrainz API" on the Settings page: today's client, untouched."""
    api = FakeMbClient()
    with mirror_enabled(_config(), api_chosen):
        assert mirror_first(api) is api
    assert no_real_connect == []


def test_the_choice_is_read_on_every_wrap_so_a_change_applies_from_the_next_task(
    no_real_connect: list[MirrorConfig],
) -> None:
    choices = [MusicBrainzSource.LOCAL_DB, MusicBrainzSource.API, MusicBrainzSource.LOCAL_DB]
    reads: list[MusicBrainzSource] = []

    def read_source() -> MusicBrainzSource:
        reads.append(choices[len(reads)])
        return reads[-1]

    api = FakeMbClient()
    with mirror_enabled(_config(), read_source):
        first = mirror_first(api)
        second = mirror_first(api)
        third = mirror_first(api)

    assert isinstance(first, MirrorFirstClient)
    assert second is api
    assert isinstance(third, MirrorFirstClient)
    assert len(reads) == 3


def test_a_scope_with_no_config_never_reads_the_choice() -> None:
    reads: list[int] = []

    def read_source() -> MusicBrainzSource:
        reads.append(1)
        return MusicBrainzSource.LOCAL_DB

    api = FakeMbClient()
    with mirror_enabled(None, read_source):
        assert mirror_first(api) is api
    assert reads == []


def test_outside_every_scope_the_choice_is_never_read(
    no_real_connect: list[MirrorConfig],
) -> None:
    """Task unit tests run outside every scope: they never open a settings connection."""
    reads: list[int] = []

    def read_source() -> MusicBrainzSource:
        reads.append(1)
        return MusicBrainzSource.LOCAL_DB

    with mirror_enabled(_config(), read_source):
        pass
    api = FakeMbClient()

    assert mirror_first(api) is api
    assert reads == []


def test_an_unreadable_choice_sends_that_task_to_the_api_with_a_warning(
    no_real_connect: list[MirrorConfig],
) -> None:
    """The settings DB can't be reached: that task uses the API; nothing crashes."""

    def read_source() -> MusicBrainzSource:
        raise StorageUnavailableError("the app database is not answering")

    api = FakeMbClient()
    with capture_logs() as logs, mirror_enabled(_config(), read_source):
        assert mirror_first(api) is api

    warnings = [e for e in logs if e["event"] == "mb_source_unreadable"]
    assert len(warnings) == 1
    assert warnings[0]["log_level"] == "warning"
    assert no_real_connect == []


class _ReadBugError(Exception):
    """Not a storage error, and no subclass of anything the code might catch."""


def test_any_other_error_reading_the_choice_is_not_swallowed(
    no_real_connect: list[MirrorConfig],
) -> None:
    def read_source() -> MusicBrainzSource:
        raise _ReadBugError("a bug")

    api = FakeMbClient()
    with mirror_enabled(_config(), read_source), pytest.raises(_ReadBugError):
        mirror_first(api)


# --- The worker's own entry module is the one root ------------------------------------------

# The Procfile's worker runs ``backend.tasks.worker_main.huey``: that module, imported by nothing
# else, registers the hooks. ``huey_app`` registers none, so a test that runs every startup hook
# of ``huey_app.huey`` (``Worker(huey).initialize()``) never switches the mirror on, and the
# staging gate's worker (``huey_app.huey``) stays on the API. The hooks are checked in a child
# process, so importing ``worker_main`` never registers them on this process's shared ``huey``.

_WORKER_PROBE = """
import json, sys
from backend.services.mb_mirror import PgMirrorReader
from backend.services.mb_mirror_first import MirrorFirstClient, mirror_first
import backend.tasks.worker_main as worker_main
from backend.tasks.huey_app import huey
from backend.domain.system import MusicBrainzSource
PgMirrorReader.open = staticmethod(lambda config: sys.exit("opened the mirror at startup"))
worker_main.read_source = lambda: MusicBrainzSource.LOCAL_DB  # no app DB in the child

class Api:
    pass

api = Api()
before = mirror_first(api) is api
worker_main.start_mirror()
during = isinstance(mirror_first(api), MirrorFirstClient)
worker_main.start_mirror()  # a second worker starts
worker_main.stop_mirror()  # the first stops; the second still runs tasks
still_on = isinstance(mirror_first(api), MirrorFirstClient)
worker_main.stop_mirror()
after = mirror_first(api) is api
print(json.dumps({
    "startup": huey._startup.get("start_mirror") is worker_main.start_mirror,
    "shutdown": huey._shutdown.get("stop_mirror") is worker_main.stop_mirror,
    "same_huey": worker_main.huey is huey,
    "before": before, "during": during, "still_on": still_on, "after": after,
}))
"""


def _probe_worker(env: dict[str, str]) -> dict[str, bool]:
    child_env = {k: v for k, v in os.environ.items() if not k.startswith("MB_MIRROR_")}
    child_env.update(env)
    done = subprocess.run(
        [sys.executable, "-c", _WORKER_PROBE],
        cwd=REPO,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, bool] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def test_the_worker_switches_the_mirror_on_at_startup_and_off_at_shutdown() -> None:
    assert _probe_worker(MIRROR_ENV) == {
        "startup": True,
        "shutdown": True,
        "same_huey": True,
        "before": True,
        "during": True,
        "still_on": True,
        "after": True,
    }


def test_the_worker_without_mirror_settings_stays_on_the_api() -> None:
    """Every other install: no mirror settings. Empty values stand in for "unset" (they also
    override whatever a .env in the child's working directory holds)."""
    result = _probe_worker(EMPTY_MIRROR_ENV)
    assert result["during"] is False
    assert result["after"] is True


_REGISTRY_PROBE = """
import importlib, json, sys
module = importlib.import_module(sys.argv[1])
registry = module.huey._registry
print(json.dumps({
    "tasks": sorted(registry._registry),
    "periodic": sorted(registry.task_to_string(task) for task in registry._periodic_tasks),
}))
"""


def _registry_of(module: str) -> dict[str, list[str]]:
    done = subprocess.run(
        [sys.executable, "-c", _REGISTRY_PROBE, module],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, list[str]] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def test_the_worker_entry_module_registers_every_task_huey_app_does() -> None:
    """The dev worker runs worker_main, staging runs huey_app: no task or periodic task may go
    missing on the dev worker (coordinator, 12-13)."""
    entry = _registry_of("backend.tasks.worker_main")
    plain = _registry_of("backend.tasks.huey_app")

    assert plain["tasks"]  # the probe reads a real registry
    assert entry == plain


_READ_SOURCE_PROBE = """
import json
import backend.db.musicbrainz_source_reads as reads
from backend.domain.system import MusicBrainzSource
asked = []
def _fake(database_url, config):
    asked.append({"url": database_url, "host": None if config is None else config.host})
    return MusicBrainzSource.API
reads.read_musicbrainz_source = _fake  # before the worker module binds it
import backend.tasks.worker_main as worker_main
print(json.dumps({"source": worker_main.read_source().value, "asked": asked}))
"""


def test_the_workers_choice_is_read_from_the_app_db_with_the_workers_config() -> None:
    url = "postgresql://worker@localhost:5432/retrostation_probe"
    child_env = {k: v for k, v in os.environ.items() if not k.startswith("MB_MIRROR_")}
    child_env.update(MIRROR_ENV)
    child_env["DATABASE_URL"] = url
    done = subprocess.run(
        [sys.executable, "-c", _READ_SOURCE_PROBE],
        cwd=REPO,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result == {"source": "api", "asked": [{"url": url, "host": "127.0.0.1"}]}


def test_huey_app_registers_no_mirror_hook() -> None:
    from backend.tasks.huey_app import huey

    assert "start_mirror" not in huey._startup
    assert "stop_mirror" not in huey._shutdown


def test_the_procfile_worker_runs_the_entry_module_and_staging_does_not() -> None:
    procfile = (REPO / "Procfile").read_text(encoding="utf-8").splitlines()
    [worker] = [line for line in procfile if line.startswith("worker:")]
    assert "backend.tasks.worker_main.huey" in worker
    assert "-w 1" in worker
    staging = _code("scripts/staging.py")
    assert "backend.tasks.huey_app.huey" in staging
    assert "worker_main" not in staging


def test_nothing_imports_the_worker_entry_module() -> None:
    importers = sorted(
        str(p.relative_to(REPO)).replace("\\", "/")
        for folder in ("backend", "scripts")
        for p in (REPO / folder).rglob("*.py")
        if "worker_main" in _code(str(p.relative_to(REPO))) and p.name != "worker_main.py"
    )
    assert importers == []


# --- Which sites wrap their client -----------------------------------------------------------

# Every site that looks up by MBID. Searches-only sites (artist_matching, identity_matching) and
# the API process (dependencies.py, one search route) gain nothing; the cache fill is R106's.
WRAPPED = {
    "backend/tasks/artist_credit_backfill_tasks.py": 1,
    "backend/tasks/artist_linking_tasks.py": 1,
    "backend/tasks/library_enrichment_tasks.py": 1,
    "backend/tasks/mb_enrichment_tasks.py": 2,
}
UNWRAPPED = [
    "backend/dependencies.py",
    "backend/tasks/cache_fill_tasks.py",
    "backend/tasks/artist_matching_tasks.py",
    "backend/tasks/identity_matching_tasks.py",
    "backend/main.py",
]


def _code(path: str) -> str:
    lines = (REPO / path).read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


@pytest.mark.parametrize(("path", "sites"), sorted(WRAPPED.items()))
def test_each_lookup_site_wraps_its_own_client(path: str, sites: int) -> None:
    """The patch point stays ``MusicBrainzApiClient(`` in the task module itself."""
    code = _code(path)
    constructions = len(re.findall(r"MusicBrainzApiClient\(", code))
    wrapped = len(re.findall(r"mirror_first\(\s*MusicBrainzApiClient\(", code))
    assert constructions == sites
    assert wrapped == sites


@pytest.mark.parametrize("path", UNWRAPPED)
def test_other_sites_do_not_touch_the_mirror(path: str) -> None:
    code = _code(path)
    assert "mirror_first" not in code
    assert "mirror_enabled" not in code


def test_only_the_worker_opens_a_scope() -> None:
    users = sorted(
        str(p.relative_to(REPO)).replace("\\", "/")
        for p in (REPO / "backend").rglob("*.py")
        if "mirror_enabled(" in _code(str(p.relative_to(REPO)))
    )
    assert users == ["backend/services/mb_mirror_first.py", "backend/tasks/worker_main.py"]
