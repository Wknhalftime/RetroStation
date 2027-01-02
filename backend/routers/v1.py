from __future__ import annotations

from fastapi import APIRouter

from backend.routers import (
    ingestion,
    library,
    link_check,
    matching,
    musicbrainz_source,
    names_by_artist,
    playlists,
    settings,
    station_liners,
    stations,
    streaming_settings,
    system_logs,
    tasks,
)

router = APIRouter(prefix="/api/v1")
router.include_router(stations.router, prefix="/stations", tags=["stations"])
router.include_router(station_liners.router, prefix="/stations", tags=["station-liners"])
router.include_router(ingestion.router, prefix="/ingestion", tags=["ingestion"])
router.include_router(library.router, prefix="/library", tags=["library"])
router.include_router(playlists.router, prefix="/playlists", tags=["playlists"])
router.include_router(matching.router, prefix="/matching", tags=["resolution"])
router.include_router(names_by_artist.router, prefix="/matching", tags=["resolution"])
router.include_router(settings.router, prefix="/settings", tags=["settings"])
router.include_router(tasks.router, prefix="/tasks", tags=["tasks"])
router.include_router(system_logs.router, prefix="/system-logs", tags=["system-logs"])
router.include_router(streaming_settings.router, prefix="/streaming", tags=["streaming-settings"])
router.include_router(link_check.router, prefix="/link-check", tags=["link-check"])
router.include_router(musicbrainz_source.router, prefix="/musicbrainz", tags=["musicbrainz-source"])
