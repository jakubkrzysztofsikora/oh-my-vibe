"""Runtime configuration for the explicitly enabled Skuba fact-check MCP."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import os

from vibe.app_server.skuba_factcheck._adapters import (
    ClaimLookupAdapter,
    DebunkerAdapter,
    DisinfoAdapter,
    FactcheckAdapters,
    LayaAdapter,
    NliAdapter,
)
from vibe.app_server.skuba_factcheck._contracts import FactcheckError
from vibe.app_server.skuba_factcheck._http import ModelHttpClient

DEFAULT_DISINFO_URL = "https://projektlustro.eu/v1/disinfo/typed-score"
DEFAULT_LAYA_URL = "https://projektlustro.eu/v1/disinfo/laya-typed-score"
DEFAULT_DEBUNKER_URL = "http://127.0.0.1:8122/v1/disinfo/debunker"
DEFAULT_NLI_URL = "http://127.0.0.1:8200/internal/stance"
DEFAULT_CLAIM_LOOKUP_URL = "http://127.0.0.1:8200/internal/match"
DISINFO_TIMEOUT_SECONDS = 30.0
DEBUNKER_TIMEOUT_SECONDS = 90.0
NLI_TIMEOUT_SECONDS = 45.0
CLAIM_LOOKUP_TIMEOUT_SECONDS = 30.0
MAX_SECRET_CHARS = 2_048

# Curated web search + fetch configuration.
# A 2026-12-26 DuckDuckGo HTML probe failed closed with upstream_error;
# the parser also fails closed on unexpected markup. No default provider is
# production-approved; validate an approved provider contract before use.
DEFAULT_SEARCH_ENDPOINT = "https://html.duckduckgo.com/html/"
DEFAULT_HTTP_ALLOWED_HOSTS: tuple[str, ...] = (
    "**.sejm.gov.pl",
    "**.nbp.pl",
    "**.gus.stat.gov.pl",
    "**.dane.gov.pl",
    "**.gov.pl",
    "**.projektlustro.eu",
    "**.demagog.org.pl",
    "**.afp.com",
)
DEFAULT_MEDIA_ALLOWED_HOSTS: tuple[str, ...] = (
    "**.facebook.com",
    "**.fbcdn.net",
    "**.fb.com",
)
SEARCH_TIMEOUT_SECONDS = 15.0
FETCH_TIMEOUT_SECONDS = 30.0
MAX_ALLOWED_HOSTS_ENTRIES = 64
MAX_ALLOWED_HOST_ENTRY_CHARS = 256


def _parse_allowed_hosts(
    raw: str | None,
    *,
    variable: str = "SKUBA_HTTP_ALLOWED_HOSTS",
    defaults: tuple[str, ...] = DEFAULT_HTTP_ALLOWED_HOSTS,
) -> tuple[str, ...]:
    """Parse a comma-separated host allowlist; fail closed on malformed input."""
    if raw is None:
        return defaults
    entries = tuple(entry.strip() for entry in raw.split(",") if entry.strip())
    if not entries or len(entries) > MAX_ALLOWED_HOSTS_ENTRIES:
        raise FactcheckError(
            "configuration_error",
            f"{variable} is empty or has too many entries; no request was sent.",
        )
    for entry in entries:
        if len(entry) > MAX_ALLOWED_HOST_ENTRY_CHARS or any(
            ch.isspace() for ch in entry
        ):
            raise FactcheckError(
                "configuration_error",
                f"{variable} contains an invalid entry; no request was sent.",
            )
    return entries


def _read_secret(values: Mapping[str, str], *names: str) -> str | None:
    """Return the first configured secret among `names`, validated fail-closed."""
    for name in names:
        secret = values.get(name)
        if secret is None:
            continue
        if not secret or len(secret) > MAX_SECRET_CHARS:
            raise FactcheckError(
                "configuration_error",
                f"{name} is empty or too long; no request was sent.",
            )
        return secret
    return None


@dataclass(frozen=True, slots=True)
class FactcheckConfig:
    disinfo_url: str = DEFAULT_DISINFO_URL
    laya_url: str = DEFAULT_LAYA_URL
    debunker_url: str = DEFAULT_DEBUNKER_URL
    nli_url: str = DEFAULT_NLI_URL
    claim_lookup_url: str = DEFAULT_CLAIM_LOOKUP_URL
    debunker_internal_secret: str | None = field(default=None, repr=False)
    nli_internal_secret: str | None = field(default=None, repr=False)
    claim_lookup_internal_secret: str | None = field(default=None, repr=False)
    allow_loopback_models: bool = False
    search_endpoint: str = DEFAULT_SEARCH_ENDPOINT
    http_allowed_hosts: tuple[str, ...] = DEFAULT_HTTP_ALLOWED_HOSTS
    media_allowed_hosts: tuple[str, ...] = DEFAULT_MEDIA_ALLOWED_HOSTS
    media_manifest_json: str | None = field(default=None, repr=False)
    search_timeout_seconds: float = SEARCH_TIMEOUT_SECONDS
    fetch_timeout_seconds: float = FETCH_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FactcheckConfig:
        values = os.environ if env is None else env
        loopback = values.get("SKUBA_MODEL_ALLOW_LOOPBACK", "").strip().lower()
        return cls(
            disinfo_url=values.get("SKUBA_DISINFO_URL", DEFAULT_DISINFO_URL).strip(),
            laya_url=values.get("SKUBA_LAYA_URL", DEFAULT_LAYA_URL).strip(),
            debunker_url=values.get("SKUBA_DEBUNKER_URL", DEFAULT_DEBUNKER_URL).strip(),
            nli_url=values.get("SKUBA_NLI_URL", DEFAULT_NLI_URL).strip(),
            claim_lookup_url=values.get(
                "SKUBA_CLAIM_LOOKUP_URL", DEFAULT_CLAIM_LOOKUP_URL
            ).strip(),
            debunker_internal_secret=_read_secret(
                values, "SKUBA_DEBUNKER_INTERNAL_SECRET"
            ),
            # /internal/stance is guarded by the commons secret,
            # /internal/match by the internal-admin secret; both travel in
            # X-Lustro-Internal-Secret. A single SKUBA_LUSTRO_INTERNAL_SECRET
            # works only when the operator runs both with the same secret.
            nli_internal_secret=_read_secret(
                values, "SKUBA_NLI_INTERNAL_SECRET", "SKUBA_LUSTRO_INTERNAL_SECRET"
            ),
            claim_lookup_internal_secret=_read_secret(
                values,
                "SKUBA_CLAIM_LOOKUP_INTERNAL_SECRET",
                "SKUBA_LUSTRO_INTERNAL_SECRET",
            ),
            allow_loopback_models=loopback in {"1", "true", "yes", "on"},
            search_endpoint=values.get(
                "SKUBA_SEARCH_ENDPOINT", DEFAULT_SEARCH_ENDPOINT
            ).strip(),
            http_allowed_hosts=_parse_allowed_hosts(
                values.get("SKUBA_HTTP_ALLOWED_HOSTS")
            ),
            media_allowed_hosts=_parse_allowed_hosts(
                values.get("SKUBA_MEDIA_ALLOWED_HOSTS"),
                variable="SKUBA_MEDIA_ALLOWED_HOSTS",
                defaults=DEFAULT_MEDIA_ALLOWED_HOSTS,
            ),
            media_manifest_json=values.get("SKUBA_MEDIA_MANIFEST_JSON"),
        )

    def build_adapters(self) -> FactcheckAdapters:
        return FactcheckAdapters(
            disinfo=DisinfoAdapter(
                ModelHttpClient(
                    kind="disinfo",
                    url=self.disinfo_url,
                    timeout_seconds=DISINFO_TIMEOUT_SECONDS,
                    allow_loopback=self.allow_loopback_models,
                )
            ),
            laya=LayaAdapter(
                ModelHttpClient(
                    kind="laya",
                    url=self.laya_url,
                    timeout_seconds=DISINFO_TIMEOUT_SECONDS,
                    allow_loopback=self.allow_loopback_models,
                )
            ),
            debunker=DebunkerAdapter(
                ModelHttpClient(
                    kind="debunker",
                    url=self.debunker_url,
                    timeout_seconds=DEBUNKER_TIMEOUT_SECONDS,
                    secret=self.debunker_internal_secret,
                )
            ),
            nli=NliAdapter(
                ModelHttpClient(
                    kind="nli",
                    url=self.nli_url,
                    timeout_seconds=NLI_TIMEOUT_SECONDS,
                    secret=self.nli_internal_secret,
                )
            ),
            claim_lookup=ClaimLookupAdapter(
                ModelHttpClient(
                    kind="claim_lookup",
                    url=self.claim_lookup_url,
                    timeout_seconds=CLAIM_LOOKUP_TIMEOUT_SECONDS,
                    secret=self.claim_lookup_internal_secret,
                )
            ),
        )


__all__ = [
    "CLAIM_LOOKUP_TIMEOUT_SECONDS",
    "DEBUNKER_TIMEOUT_SECONDS",
    "DEFAULT_CLAIM_LOOKUP_URL",
    "DEFAULT_DEBUNKER_URL",
    "DEFAULT_DISINFO_URL",
    "DEFAULT_HTTP_ALLOWED_HOSTS",
    "DEFAULT_LAYA_URL",
    "DEFAULT_MEDIA_ALLOWED_HOSTS",
    "DEFAULT_NLI_URL",
    "DEFAULT_SEARCH_ENDPOINT",
    "DISINFO_TIMEOUT_SECONDS",
    "FETCH_TIMEOUT_SECONDS",
    "NLI_TIMEOUT_SECONDS",
    "SEARCH_TIMEOUT_SECONDS",
    "FactcheckConfig",
]
