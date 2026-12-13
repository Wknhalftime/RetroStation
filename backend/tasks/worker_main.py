"""The Huey worker's own entry module: the Procfile's worker runs ``worker_main.huey`` (AUD-R107).

It is ``huey_app``'s queue, with every task ``huey_app`` registers, plus two hooks that switch
the local MusicBrainz copy on while the worker runs. They live here, not on ``huey_app``: a test
that runs every startup hook of ``huey_app.huey`` would otherwise switch the copy on for the rest
of its process, and the staging gate's worker (``huey_app.huey``) stays on the API so its runs
keep their request counts. Nothing imports this module.

With ``MB_MIRROR_*`` unset the hooks open a scope that adds nothing: every lookup uses the API.
"""

from __future__ import annotations

from contextlib import AbstractContextManager

from backend.config import get_settings
from backend.db.musicbrainz_source_reads import read_musicbrainz_source
from backend.domain.system import MusicBrainzSource
from backend.services.mb_mirror import mirror_config
from backend.services.mb_mirror_first import mirror_enabled
from backend.tasks.huey_app import huey

__all__ = ["huey", "read_source", "start_mirror", "stop_mirror"]

# One scope per started worker; Huey runs the hooks once per worker.
_scopes: list[AbstractContextManager[None]] = []


def read_source() -> MusicBrainzSource:
    """The Settings page's MusicBrainz source, read from the app database with this worker's
    settings."""
    settings = get_settings()
    return read_musicbrainz_source(settings.database_url, mirror_config(settings))


@huey.on_startup()  # type: ignore[untyped-decorator]
def start_mirror() -> None:
    """Switch the local copy on for this worker's tasks (when one is set up)."""
    scope = mirror_enabled(mirror_config(get_settings()), read_source)
    scope.__enter__()
    _scopes.append(scope)


@huey.on_shutdown()  # type: ignore[untyped-decorator]
def stop_mirror() -> None:
    """Close one worker's scope; the copy stays on while another worker's is open."""
    if _scopes:
        _scopes.pop().__exit__(None, None, None)
