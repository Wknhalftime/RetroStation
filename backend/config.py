import re
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_BACKSLASH_DIGIT = re.compile(r"\\\d")
# A Windows path whose separators honcho read as escapes: D:\x\y.exe arrives as D:xy.exe.
_SEPARATORS_STRIPPED = re.compile(r"^[A-Za-z]:[A-Za-z][^/\\]*$")
_DEV_TOKEN = "dev-token"
_EXAMPLE_TOKEN = "change-me-before-use"  # the placeholder in .env.example
_PLACEHOLDER_TOKENS = frozenset({_DEV_TOKEN, _EXAMPLE_TOKEN})
_LOOPBACK_CLIENTS = ("127.0.0.1", "::1")
_LOOPBACK_SCHEMES = frozenset({"http", "https"})

type BindHost = IPv4Address | IPv6Address | Literal["localhost"]
"""Where the API listens: an address, or ``localhost`` (D24, D45). A host name is refused."""


def _is_loopback(host: BindHost) -> bool:
    return host == "localhost" or host.is_loopback


def is_on_this_machine(url: str) -> bool:
    """Whether *url* is an http(s) URL whose host is this machine's loopback: ``localhost`` or a
    loopback address (AUD-R108's unpaced endpoints)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:  # a malformed IPv6 literal
        return False
    if parts.scheme not in _LOOPBACK_SCHEMES or not host:
        return False
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:  # a host name, not an address
        return False


def callback_base_url(host: BindHost, port: int) -> str:
    """The URL a session engine calls back on, in the bound address family (D24).

    A wildcard bind is reached on that family's loopback: ``0.0.0.0`` on 127.0.0.1 and
    ``::`` on ``[::1]``.
    """
    if host == "localhost":
        return f"http://localhost:{port}"
    if isinstance(host, IPv4Address):
        return f"http://{'127.0.0.1' if host.is_unspecified else host}:{port}"
    return f"http://[{'::1' if host.is_unspecified else host}]:{port}"


def is_internal_client(client_host: str, server_host: BindHost) -> bool:
    """Whether a request comes from this machine: loopback, or the bound address itself."""
    if client_host in _LOOPBACK_CLIENTS:
        return True
    specific = server_host != "localhost" and not server_host.is_unspecified
    return specific and client_host == str(server_host)


class Settings(BaseSettings):
    database_url: str = "postgresql://retrostation:retrostation-dev@localhost:5432/retrostation"
    airwave_token: str = "dev-token"
    log_level: str = "INFO"
    mb_auto_link_score: int = 95
    mb_score_gap: int = 10
    # MusicBrainz payloads for a given MBID do not change; refresh by clearing mb_cache.
    mb_cache_ttl_days: int = 3650
    strong_match_threshold: int = 80
    min_presentation_score: int = 56
    broadcast_name_max_len: int = 30
    library_scan_paths: list[str] = []
    # Tune-in streaming (docs/superpowers/specs/2026-09-27-tune-in-streaming-design.md).
    # None disables streaming.
    liquidsoap_path: Path | None = None
    # Generated filler/intro audio, per-session logs and Liquidsoap's script cache.
    stream_work_dir: Path = Path("var/stream")
    ffmpeg_path: str = "ffmpeg"
    # Where the API listens (D24): 0.0.0.0 or a LAN address serves the LAN.
    server_host: BindHost = IPv4Address("127.0.0.1")
    server_port: int = 8010
    # Streaming is opt-in: it warms Liquidsoap's cache and prunes logs at startup.
    stream_enabled: bool = False
    # Physical cores kept for listener sessions (R18): sessions run there at above-normal
    # priority and the harness keeps off them; D91's listener limit is 4 a core. 0: none.
    stream_reserved_cores: int = 2
    # The frontend origins the API answers (CORS): the dev frontend's by default. A
    # comma-separated CORS_ORIGINS adds staging's (phase 4.2 PR 2, the staging port).
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    # The local MusicBrainz copy (AUD-R107). The Huey worker reads lookups by MBID there first
    # when host, user and password are all set; unset on every install without a copy. The
    # password lives only here, in .env: it is never logged or shown.
    mb_mirror_host: str | None = None
    mb_mirror_port: int = 5433
    mb_mirror_db: str = "musicbrainz_db"
    mb_mirror_user: str | None = None
    mb_mirror_password: SecretStr | None = None
    # The local MusicBrainz search service (AUD-R108), e.g. http://127.0.0.1:5000/ws/2: the cache
    # fill's two name searches may go there first, once the musicbrainz_search_source setting
    # says local_db. Empty is unset; a URL off this machine stops startup.
    mb_local_search_url: str | None = None

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _cors_origins_list(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("mb_local_search_url")
    @classmethod
    def _local_search_url_on_this_machine(cls, value: str | None) -> str | None:
        """AUD-R108: empty is unset; anything but a loopback http(s) URL is refused, because the
        local search service's requests are not paced."""
        if value is None or not value.strip():
            return None
        if not is_on_this_machine(value.strip()):
            raise ValueError(
                f"MB_LOCAL_SEARCH_URL (.env): must be a loopback http(s) URL on this machine, such"
                f" as http://127.0.0.1:5000/ws/2, got {value!r}"
            )
        return value.strip()

    @field_validator("server_port")
    @classmethod
    def _server_port_in_range(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError(f"SERVER_PORT (.env): must be 1..65535, got {value}")
        return value

    @field_validator("stream_reserved_cores")
    @classmethod
    def _reserved_cores_not_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError(f"STREAM_RESERVED_CORES (.env): must be 0 or more, got {value}")
        return value

    @model_validator(mode="after")
    def _lan_bind_needs_a_real_token(self) -> Self:
        if not _is_loopback(self.server_host) and self.airwave_token in _PLACEHOLDER_TOKENS:
            raise ValueError(
                f"SERVER_HOST (.env): binding {self.server_host} exposes the API beyond this "
                "machine; set AIRWAVE_TOKEN (.env) to a secret first"
            )
        return self

    @field_validator("liquidsoap_path")
    @classmethod
    def _liquidsoap_path_usable(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        if _BACKSLASH_DIGIT.search(str(value)):
            raise ValueError(
                f"LIQUIDSOAP_PATH (.env): {value} contains a backslash followed by a digit; "
                "Liquidsoap 2.4.5 crashes at startup from such a path"
            )
        if not value.is_file():
            hint = ""
            if _SEPARATORS_STRIPPED.match(str(value)):
                hint = (
                    "; looks like the backslashes were removed (honcho reads .env); "
                    "use forward slashes"
                )
            raise ValueError(f"LIQUIDSOAP_PATH (.env): not an existing file: {value}{hint}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
