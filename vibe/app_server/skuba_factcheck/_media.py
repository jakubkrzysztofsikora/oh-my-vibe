"""Deterministic, bounded media signals for the curated Skuba MCP server.

Media is resolved from a code-owned manifest by opaque ID. Models never supply
or receive media URLs. Measurements and provenance markers are evidence for
human review, never an authenticity, manipulation, or AI-generation verdict.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Annotated, Any, Literal, Protocol, cast
from urllib.parse import urljoin, urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from vibe.app_server.skuba_factcheck._contracts import FactcheckError
from vibe.app_server.skuba_factcheck._web import (
    TransportFactory,
    _build_timeout,
    _check_content_encoding,
    _check_host_allowlist,
    _read_bounded_body,
    _validate_https_url,
    _web_fetch_config,
)
from vibe.app_server.web_tools._html import parse_media_type
from vibe.app_server.web_tools._ssrf import (
    DnsResolver,
    PinnedDNSNetworkBackend,
    PinnedWebFetchTransport,
    SSRFError,
    resolve_and_validate_host,
)
from vibe.core.tools.builtins.web_fetch import ValidatedUrl, is_loopback_hostname
from vibe.utils.http import VibeAsyncHTTPClient, build_ssl_context

MAX_MANIFEST_CHARS = 64 * 1024
MAX_MEDIA_BYTES = 32 * 1024 * 1024
MAX_MEDIA_SOURCES = 12
MAX_MEDIA_ID_CHARS = 128
MAX_COMMAND_OUTPUT_BYTES = 1024 * 1024
MAX_RAW_FRAME_BYTES = 4 * 1024 * 1024
MAX_ANALYSIS_DIMENSION = 1024
MAX_VIDEO_FRAME_WIDTH = 160
MAX_VIDEO_FRAME_HEIGHT = 90
MAX_VIDEO_SAMPLES = 12
MAX_SCENE_CUTS = 32
MAX_TAGS = 16
MAX_STREAMS = 16
MAX_URL_CHARS = 2_048
MAX_SOURCE_DIMENSION = 100_000
MAX_FETCH_TIMEOUT_SECONDS = 60.0
MAX_REDIRECTS = 3
FREEZE_SAMPLE_PAIRS = 2
HTTPS_PORT = 443
HTTP_OK = 200
COMMAND_TIMEOUT_SECONDS = 10.0
FETCH_TIMEOUT_SECONDS = 30.0
MAX_CONTROL_CHAR_CODE = 32


def _tool_path(name: str, default: str) -> str:
    value = os.environ.get(name, default)
    if not value.startswith("/") or any(
        ord(character) < MAX_CONTROL_CHAR_CODE for character in value
    ):
        raise FactcheckError("configuration_error", "Media tool path is invalid.")
    return value


FFPROBE = _tool_path("SKUBA_FFPROBE", "/opt/homebrew/bin/ffprobe")
FFMPEG = _tool_path("SKUBA_FFMPEG", "/opt/homebrew/bin/ffmpeg")
EXIFTOOL = _tool_path("SKUBA_EXIFTOOL", "/opt/homebrew/bin/exiftool")

MEDIA_FORENSICS_WARNING = (
    "Deterministic signals only, not an authenticity, manipulation, or "
    "AI-generation verdict. C2PA markers are not cryptographic validation. "
    "Sampled image/video measurements can miss edits and require human review."
)

_MEDIA_REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "media_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_MEDIA_ID_CHARS,
            "description": "Opaque media ID from the code-owned context manifest; never a URL or path.",
        }
    },
    "required": ["media_id"],
    "additionalProperties": False,
}
type MediaRequestSchema = Annotated[object, WithJsonSchema(_MEDIA_REQUEST_SCHEMA)]

_MEDIA_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_PTS_TIME_RE = re.compile(rb"pts_time:([0-9]+(?:\.[0-9]+)?)")
_SAFE_TAG_KEYS = frozenset({
    "AIModel",
    "CreateDate",
    "CreatorTool",
    "DateTimeOriginal",
    "Generator",
    "GeneratorModel",
    "Make",
    "ModifyDate",
    "Model",
    "ProcessingSoftware",
    "Software",
    "com.apple.quicktime.software",
    "creation_time",
    "encoder",
})
_DATE_TAG_KEYS = frozenset({
    "CreateDate",
    "DateTimeOriginal",
    "ModifyDate",
    "creation_time",
})


class MediaTag(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    key: str = Field(min_length=1, max_length=128)
    value: str = Field(min_length=1, max_length=256)


class MediaStream(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    index: int = Field(ge=0)
    codec_type: str | None = Field(default=None, max_length=64)
    codec_name: str | None = Field(default=None, max_length=64)
    width: int | None = Field(default=None, ge=1, le=100_000)
    height: int | None = Field(default=None, ge=1, le=100_000)
    duration: float | None = Field(default=None, ge=0, le=86_400)
    frame_rate: str | None = Field(default=None, max_length=64)


class MediaToolStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tool: Literal["ffprobe", "exiftool", "ffmpeg_image", "ffmpeg_video", "c2patool"]
    status: Literal["ok", "unavailable", "failed"]
    code: str = Field(min_length=1, max_length=64)


class MediaProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    manifest_marker_present: bool
    validation_status: Literal["unavailable", "passed", "failed"]
    validator: str = Field(min_length=1, max_length=128)
    ai_verdict: Literal["not_assessed"]


class MediaImageSignals(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    analysis_width: int = Field(ge=1, le=MAX_ANALYSIS_DIMENSION)
    analysis_height: int = Field(ge=1, le=MAX_ANALYSIS_DIMENSION)
    mean_luma: float = Field(ge=0, le=255)
    luma_variance: float = Field(ge=0)
    horizontal_mean_absolute_difference: float = Field(ge=0, le=255)
    vertical_mean_absolute_difference: float = Field(ge=0, le=255)
    ela_mean_absolute_difference: float | None = Field(default=None, ge=0, le=255)


class MediaVideoSignals(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sampled_frame_count: int = Field(ge=1, le=MAX_VIDEO_SAMPLES)
    frame_sha256: list[str] = Field(min_length=1, max_length=MAX_VIDEO_SAMPLES)
    exact_duplicate_sample_pairs: int = Field(ge=0, le=MAX_VIDEO_SAMPLES - 1)
    mean_absolute_frame_difference: float | None = Field(default=None, ge=0, le=255)
    freeze_sample_suspect: bool
    scene_cut_candidates_seconds: list[float] = Field(max_length=MAX_SCENE_CUTS)


class MediaReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    usage: Literal["deterministic_signals_only"]
    content_quarantine: Literal["untrusted_media_metadata"]
    media_id: str = Field(min_length=1, max_length=MAX_MEDIA_ID_CHARS)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_count: int = Field(ge=1, le=MAX_MEDIA_BYTES)
    detected_kind: Literal["image", "video", "unknown"]
    source_content_type: str = Field(min_length=1, max_length=128)
    source_redirect_count: int = Field(ge=0, le=3)
    metadata_status: Literal["ok", "partial", "unavailable"]
    container_format: str | None = Field(default=None, max_length=128)
    container_duration_seconds: float | None = Field(default=None, ge=0, le=86_400)
    streams: list[MediaStream] = Field(max_length=16)
    timestamps: list[MediaTag] = Field(max_length=16)
    generator_fields: list[MediaTag] = Field(max_length=16)
    gps_metadata_present: bool
    provenance: MediaProvenance
    image: MediaImageSignals | None
    video: MediaVideoSignals | None
    tools: list[MediaToolStatus] = Field(max_length=8)
    truncated: bool
    warning: str


@dataclass(frozen=True, slots=True)
class MediaRequest:
    media_id: str


@dataclass(frozen=True, slots=True)
class MediaSource:
    media_id: str
    url: str
    kind: Literal["image", "video", "auto"]


@dataclass(frozen=True, slots=True)
class _ProbeMetadata:
    container: tuple[str, float | None] | None
    streams: list[MediaStream]
    tags: list[MediaTag]
    dimensions: tuple[int, int] | None
    gps_present: bool
    truncated: bool


@dataclass(frozen=True, slots=True)
class FetchedMedia:
    body: bytes
    content_type: str
    redirect_count: int


@dataclass(frozen=True, slots=True)
class CommandResult:
    stdout: bytes
    stderr: bytes


class CommandRunner(Protocol):
    async def run(
        self,
        argv: tuple[str, ...],
        *,
        timeout_seconds: float,
        stdout_limit: int,
        stderr_limit: int,
    ) -> CommandResult: ...


class MediaFetcher(Protocol):
    async def fetch(self, source: MediaSource) -> FetchedMedia: ...


def _safe_error(code: str, message: str) -> FactcheckError:
    return FactcheckError(code, message)


def _clean_tag(value: object) -> str | None:
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", str(value)).strip()
    return cleaned[:256] if cleaned else None


def _tags(value: object, *, dates_only: bool = False) -> list[MediaTag]:
    if not isinstance(value, dict):
        return []
    rows: list[MediaTag] = []
    for key, raw in value.items():
        if not isinstance(key, str):
            continue
        normalized = key.split(":", 1)[-1]
        if normalized not in _SAFE_TAG_KEYS or (
            dates_only and normalized not in _DATE_TAG_KEYS
        ):
            continue
        cleaned = _clean_tag(raw)
        if cleaned is not None:
            rows.append(MediaTag(key=normalized[:128], value=cleaned))
        if len(rows) >= MAX_TAGS:
            break
    return rows


def parse_media_request(raw: object) -> MediaRequest:
    if type(raw) is not dict or set(raw) != {"media_id"}:
        raise _safe_error("invalid_request", "Request must contain exactly media_id.")
    media_id = raw["media_id"]
    if type(media_id) is not str or _MEDIA_ID_RE.fullmatch(media_id) is None:
        raise _safe_error(
            "invalid_request", "media_id must be an opaque manifest identifier."
        )
    return MediaRequest(media_id=media_id)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _manifest_url(raw: object) -> str:
    if type(raw) is not str or not raw or len(raw) > MAX_URL_CHARS:
        raise _safe_error(
            "configuration_error", "Media manifest contains an invalid URL."
        )
    try:
        split = urlsplit(raw)
        port = split.port or HTTPS_PORT
    except ValueError:
        raise _safe_error(
            "configuration_error", "Media manifest contains an invalid URL."
        ) from None
    if split.scheme != "https" or port != HTTPS_PORT or not split.hostname:
        raise _safe_error(
            "configuration_error", "Media manifest contains an invalid URL."
        )
    if split.username or split.password or split.query or split.fragment:
        raise _safe_error(
            "configuration_error",
            "Media URLs must be credential-free HTTPS without query or fragment.",
        )
    return raw


def parse_media_manifest(raw: str | None) -> dict[str, MediaSource]:
    if raw is None or raw == "":
        return {}
    if len(raw) > MAX_MANIFEST_CHARS:
        raise _safe_error("configuration_error", "Media manifest is too large.")
    try:
        body = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise _safe_error(
            "configuration_error", "Media manifest is invalid JSON."
        ) from None
    if (
        type(body) is not dict
        or set(body) != {"version", "media"}
        or type(body["version"]) is not int
        or body["version"] != 1
    ):
        raise _safe_error(
            "configuration_error", "Media manifest has an unsupported shape."
        )
    rows = body["media"]
    if type(rows) is not list or len(rows) > MAX_MEDIA_SOURCES:
        raise _safe_error("configuration_error", "Media manifest has too many entries.")
    sources: dict[str, MediaSource] = {}
    for row in rows:
        if type(row) is not dict or set(row) != {"media_id", "url", "kind"}:
            raise _safe_error(
                "configuration_error", "Media manifest entry has an invalid shape."
            )
        request = parse_media_request({"media_id": row["media_id"]})
        kind = row["kind"]
        if (
            type(kind) is not str
            or kind not in {"image", "video", "auto"}
            or request.media_id in sources
        ):
            raise _safe_error(
                "configuration_error", "Media manifest entry is invalid or duplicated."
            )
        sources[request.media_id] = MediaSource(
            media_id=request.media_id,
            url=_manifest_url(row["url"]),
            kind=cast(Literal["image", "video", "auto"], kind),
        )
    return sources


class SystemCommandRunner:
    """Direct argv execution with timeout, output caps, and no shell."""

    async def run(
        self,
        argv: tuple[str, ...],
        *,
        timeout_seconds: float,
        stdout_limit: int,
        stderr_limit: int,
    ) -> CommandResult:
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={
                    "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin",
                    "LANG": "C",
                },
            )
        except (OSError, ValueError):
            raise _safe_error(
                "tool_unavailable", "Media analysis tool is unavailable."
            ) from None

        async def read_stream(stream: asyncio.StreamReader | None, limit: int) -> bytes:
            if stream is None:
                return b""
            body = bytearray()
            while chunk := await stream.read(64 * 1024):
                body.extend(chunk)
                if len(body) > limit:
                    raise _safe_error(
                        "response_too_large", "Media tool output exceeds its bound."
                    )
            return bytes(body)

        readers = (
            asyncio.create_task(read_stream(process.stdout, stdout_limit)),
            asyncio.create_task(read_stream(process.stderr, stderr_limit)),
        )

        async def read_and_wait() -> tuple[bytes, bytes]:
            stdout, stderr = await asyncio.gather(*readers)
            await process.wait()
            return stdout, stderr

        try:
            stdout, stderr = await asyncio.wait_for(
                read_and_wait(), timeout=timeout_seconds
            )
        except TimeoutError:
            raise _safe_error(
                "tool_timeout", "Media analysis tool timed out."
            ) from None
        finally:
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            try:
                if process.returncode is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
            finally:
                await process.wait()
        if process.returncode != 0:
            raise _safe_error("tool_failed", "Media analysis tool rejected the input.")
        return CommandResult(stdout=stdout, stderr=stderr)


class MediaFetchClient:
    """Credentialess, allowlisted, DNS-pinned binary fetch with bounded redirects."""

    def __init__(
        self,
        *,
        allowed_hosts: tuple[str, ...],
        timeout_seconds: float = FETCH_TIMEOUT_SECONDS,
        resolver: DnsResolver | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._allowed_hosts = allowed_hosts
        self._timeout_seconds = timeout_seconds
        self._resolver = resolver
        self._transport_factory = transport_factory

    async def fetch(self, source: MediaSource) -> FetchedMedia:
        if not 0 < self._timeout_seconds <= MAX_FETCH_TIMEOUT_SECONDS:
            raise _safe_error(
                "configuration_error", "Media fetch timeout is outside its bounds."
            )
        current = _validate_https_url(source.url, purpose="media")
        _check_host_allowlist(current.host, self._allowed_hosts)
        if is_loopback_hostname(current.host):
            raise _safe_error(
                "host_not_allowed", "Loopback media targets are not permitted."
            )
        ssl_context = build_ssl_context(include_client_cert=False)
        network_backend = PinnedDNSNetworkBackend()
        owned_transport: httpx2.AsyncBaseTransport | None = None
        if self._transport_factory is not None:
            transport = self._transport_factory()
        else:
            owned_transport = PinnedWebFetchTransport(
                ssl_context=ssl_context, network_backend=network_backend
            )
            transport = owned_transport
        try:
            return await self._fetch_with_redirects(
                current, transport=transport, network_backend=network_backend
            )
        except FactcheckError:
            raise
        except (httpx2.HTTPError, httpx2.InvalidURL, OSError):
            raise _safe_error(
                "upstream_unavailable",
                "Media request failed; no response was accepted.",
            ) from None
        finally:
            if owned_transport is not None:
                await owned_transport.aclose()

    async def _fetch_with_redirects(
        self,
        initial: ValidatedUrl,
        *,
        transport: httpx2.AsyncBaseTransport,
        network_backend: PinnedDNSNetworkBackend,
    ) -> FetchedMedia:
        current = initial
        async with VibeAsyncHTTPClient(
            transport=transport,
            timeout=_build_timeout(self._timeout_seconds),
            follow_redirects=False,
        ) as client:
            for redirect_count in range(MAX_REDIRECTS + 1):
                await self._pin_hop(current, transport, network_backend)
                client.cookies.clear()
                async with client.stream(
                    "GET",
                    current.url,
                    headers={
                        "User-Agent": "SkubaFactcheck/0.1 (deterministic media analysis)",
                        "Accept": "image/*,video/*,application/octet-stream;q=0.5",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    _check_content_encoding(response, purpose="Media target")
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if redirect_count == MAX_REDIRECTS:
                            raise _safe_error(
                                "too_many_redirects",
                                "Media fetch exceeded three redirects.",
                            )
                        location = response.headers.get("location")
                        if not location:
                            raise _safe_error(
                                "invalid_response",
                                "Media redirect has no Location header.",
                            )
                        current = _validate_https_url(
                            urljoin(current.url, location), purpose="media redirect"
                        )
                        _check_host_allowlist(current.host, self._allowed_hosts)
                        continue
                    if response.status_code != HTTP_OK:
                        raise _safe_error(
                            "upstream_error",
                            f"Media target returned HTTP {response.status_code}.",
                        )
                    content_type = parse_media_type(
                        response.headers.get("content-type", "application/octet-stream")
                    )
                    if not (
                        content_type.startswith("image/")
                        or content_type.startswith("video/")
                        or content_type == "application/octet-stream"
                    ):
                        raise _safe_error(
                            "invalid_response",
                            "Media target returned an unsupported content type.",
                        )
                    body = await _read_bounded_body(
                        response, MAX_MEDIA_BYTES, purpose="Media"
                    )
                    if not body:
                        raise _safe_error(
                            "invalid_response", "Media target returned an empty body."
                        )
                    return FetchedMedia(
                        body=body,
                        content_type=content_type[:128],
                        redirect_count=redirect_count,
                    )
        raise _safe_error("too_many_redirects", "Media fetch exceeded three redirects.")

    async def _pin_hop(
        self,
        current: ValidatedUrl,
        transport: httpx2.AsyncBaseTransport,
        network_backend: PinnedDNSNetworkBackend,
    ) -> None:
        _check_host_allowlist(current.host, self._allowed_hosts)
        config = _web_fetch_config(current.host, self._allowed_hosts)
        via_proxy = bool(
            isinstance(transport, PinnedWebFetchTransport)
            and transport.uses_proxy_for(httpx2.URL(current.url))
        )
        try:
            ips = await resolve_and_validate_host(
                current.host,
                current.port,
                config,
                resolver=self._resolver,
                via_proxy=via_proxy,
            )
        except (SSRFError, OSError, ValueError):
            raise _safe_error(
                "endpoint_refused", "Media target failed host or address policy."
            ) from None
        if ips:
            network_backend.pin(current.host, current.port, ips)


class MediaAnalyzer:
    """Resolve opaque IDs and emit bounded deterministic media signals."""

    def __init__(
        self,
        *,
        manifest_json: str | None,
        allowed_hosts: tuple[str, ...],
        fetcher: MediaFetcher | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self._sources = parse_media_manifest(manifest_json)
        self._fetcher = fetcher or MediaFetchClient(allowed_hosts=allowed_hosts)
        self._runner = runner or SystemCommandRunner()

    async def analyze(self, request: MediaRequest) -> MediaReport:
        source = self._sources.get(request.media_id)
        if source is None:
            raise _safe_error(
                "media_not_found", "Media ID is absent from the code-owned manifest."
            )
        fetched = await self._fetcher.fetch(source)
        return await self.analyze_bytes(
            source,
            fetched.body,
            content_type=fetched.content_type,
            redirect_count=fetched.redirect_count,
        )

    async def analyze_bytes(
        self,
        source: MediaSource,
        body: bytes,
        *,
        content_type: str,
        redirect_count: int = 0,
    ) -> MediaReport:
        if not body or len(body) > MAX_MEDIA_BYTES:
            raise _safe_error(
                "invalid_response", "Media byte count is outside its bounds."
            )
        kind, suffix = _detect_kind(body, source.kind)
        digest = hashlib.sha256(body).hexdigest()
        tools: list[MediaToolStatus] = []
        with _MediaTempDirectory() as directory:
            path = Path(directory) / f"input{suffix}"
            path.write_bytes(body)
            metadata = await self._read_metadata(path, tools)
            timestamps = _merge_tags(metadata.tags, dates_only=True)
            generator_fields = [
                tag for tag in metadata.tags if tag.key not in _DATE_TAG_KEYS
            ]
            image_signals: MediaImageSignals | None = None
            video_signals: MediaVideoSignals | None = None
            if kind == "image" and metadata.dimensions is not None:
                image_signals = await self._image_signals(
                    path, metadata.dimensions, tools
                )
            elif kind == "video":
                video_signals = await self._video_signals(path, tools)
        marker_present = any(
            marker in body for marker in (b"c2pa", b"c2ma", b"ContentCredentials")
        )
        tool_failed = any(tool.status != "ok" for tool in tools)
        all_tools_failed = bool(tools) and all(tool.status != "ok" for tool in tools)
        metadata_status = (
            "unavailable"
            if not tools or all_tools_failed
            else "partial"
            if tool_failed
            else "ok"
        )
        return MediaReport(
            usage="deterministic_signals_only",
            content_quarantine="untrusted_media_metadata",
            media_id=source.media_id,
            sha256=digest,
            byte_count=len(body),
            detected_kind=kind,
            source_content_type=content_type[:128] or "application/octet-stream",
            source_redirect_count=redirect_count,
            metadata_status=metadata_status,
            container_format=metadata.container[0] if metadata.container else None,
            container_duration_seconds=(
                metadata.container[1] if metadata.container else None
            ),
            streams=metadata.streams,
            timestamps=timestamps[:MAX_TAGS],
            generator_fields=generator_fields[:MAX_TAGS],
            gps_metadata_present=metadata.gps_present,
            provenance=MediaProvenance(
                manifest_marker_present=marker_present,
                validation_status="unavailable",
                validator="c2patool not configured; markers are not validation",
                ai_verdict="not_assessed",
            ),
            image=image_signals,
            video=video_signals,
            tools=tools[:8],
            truncated=metadata.truncated,
            warning=MEDIA_FORENSICS_WARNING,
        )

    async def _read_metadata(
        self, path: Path, tools: list[MediaToolStatus]
    ) -> _ProbeMetadata:
        probe = await self._run_tool(
            "ffprobe",
            FFPROBE,
            (
                FFPROBE,
                "-v",
                "error",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                "--",
                str(path),
            ),
            tools,
        )
        exif = await self._run_tool(
            "exiftool",
            EXIFTOOL,
            (EXIFTOOL, "-json", "-G1", "-a", "-s", "--", str(path)),
            tools,
        )
        probe_body = _json_object(probe.stdout if probe else None)
        exif_body = _json_object(exif.stdout if exif else None, array=True)
        container, streams, probe_tags, dimensions, truncated = _probe_fields(
            probe_body
        )
        tags = _merge_tags(probe_tags, _exif_fields(exif_body))
        return _ProbeMetadata(
            container=container,
            streams=streams,
            tags=tags,
            dimensions=dimensions,
            gps_present=_gps_present(exif_body),
            truncated=truncated or len(tags) >= MAX_TAGS,
        )

    async def _run_tool(
        self,
        name: Literal["ffprobe", "exiftool", "ffmpeg_image", "ffmpeg_video"],
        executable: str,
        argv: tuple[str, ...],
        tools: list[MediaToolStatus],
        *,
        stdout_limit: int = MAX_COMMAND_OUTPUT_BYTES,
        stderr_limit: int = MAX_COMMAND_OUTPUT_BYTES,
    ) -> CommandResult | None:
        try:
            result = await self._runner.run(
                argv,
                timeout_seconds=COMMAND_TIMEOUT_SECONDS,
                stdout_limit=stdout_limit,
                stderr_limit=stderr_limit,
            )
        except FactcheckError as error:
            status = "unavailable" if error.code == "tool_unavailable" else "failed"
            tools.append(
                MediaToolStatus(tool=name, status=status, code=error.code[:64])
            )
            return None
        tools.append(MediaToolStatus(tool=name, status="ok", code="ok"))
        return result

    async def _image_signals(
        self, path: Path, dimensions: tuple[int, int], tools: list[MediaToolStatus]
    ) -> MediaImageSignals | None:
        width, height = _scaled_dimensions(*dimensions)
        raw = await self._raw_gray_frame(path, width, height, tools)
        if raw is None or len(raw) != width * height:
            return None
        mean, variance, horizontal, vertical = _gray_metrics(raw, width, height)
        ela_difference: float | None = None
        with _MediaTempDirectory() as directory:
            recompressed = Path(directory) / "ela.jpg"
            encoded = await self._run_tool(
                "ffmpeg_image",
                FFMPEG,
                (
                    FFMPEG,
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale={width}:{height}",
                    "-q:v",
                    "10",
                    "-f",
                    "mjpeg",
                    "pipe:1",
                ),
                tools,
                stdout_limit=MAX_RAW_FRAME_BYTES,
            )
            if encoded is not None and encoded.stdout:
                recompressed.write_bytes(encoded.stdout)
                decoded = await self._raw_gray_frame(recompressed, width, height, tools)
                if decoded is not None and len(decoded) == len(raw):
                    ela_difference = sum(
                        abs(left - right)
                        for left, right in zip(raw, decoded, strict=True)
                    ) / len(raw)
        return MediaImageSignals(
            analysis_width=width,
            analysis_height=height,
            mean_luma=mean,
            luma_variance=variance,
            horizontal_mean_absolute_difference=horizontal,
            vertical_mean_absolute_difference=vertical,
            ela_mean_absolute_difference=ela_difference,
        )

    async def _raw_gray_frame(
        self, path: Path, width: int, height: int, tools: list[MediaToolStatus]
    ) -> bytes | None:
        result = await self._run_tool(
            "ffmpeg_image",
            FFMPEG,
            (
                FFMPEG,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-vf",
                f"scale={width}:{height}",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "pipe:1",
            ),
            tools,
            stdout_limit=min(MAX_RAW_FRAME_BYTES, width * height + 1),
        )
        return result.stdout if result else None

    async def _video_signals(
        self, path: Path, tools: list[MediaToolStatus]
    ) -> MediaVideoSignals | None:
        frame_size = MAX_VIDEO_FRAME_WIDTH * MAX_VIDEO_FRAME_HEIGHT
        sampled = await self._run_tool(
            "ffmpeg_video",
            FFMPEG,
            (
                FFMPEG,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-vf",
                f"thumbnail=n={MAX_VIDEO_SAMPLES},scale={MAX_VIDEO_FRAME_WIDTH}:{MAX_VIDEO_FRAME_HEIGHT}",
                "-vsync",
                "0",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "pipe:1",
            ),
            tools,
            stdout_limit=frame_size * MAX_VIDEO_SAMPLES + 1,
        )
        cuts = await self._run_tool(
            "ffmpeg_video",
            FFMPEG,
            (
                FFMPEG,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-vf",
                "select='gt(scene,0.25)',showinfo",
                "-an",
                "-f",
                "null",
                "-",
            ),
            tools,
        )
        if sampled is None or not sampled.stdout or len(sampled.stdout) % frame_size:
            return None
        frames = [
            sampled.stdout[offset : offset + frame_size]
            for offset in range(
                0, min(len(sampled.stdout), frame_size * MAX_VIDEO_SAMPLES), frame_size
            )
        ]
        if not frames:
            return None
        differences = [
            sum(
                abs(left - right) for left, right in zip(previous, current, strict=True)
            )
            / frame_size
            for previous, current in zip(frames, frames[1:], strict=False)
        ]
        duplicate_pairs = sum(
            previous == current
            for previous, current in zip(frames, frames[1:], strict=False)
        )
        longest_duplicates = longest = 0
        for previous, current in zip(frames, frames[1:], strict=False):
            longest = longest + 1 if previous == current else 0
            longest_duplicates = max(longest_duplicates, longest)
        scene_cuts: list[float] = []
        if cuts is not None:
            for match in _PTS_TIME_RE.finditer(cuts.stderr):
                value = float(match.group(1))
                if math.isfinite(value) and value >= 0:
                    scene_cuts.append(value)
                if len(scene_cuts) >= MAX_SCENE_CUTS:
                    break
        return MediaVideoSignals(
            sampled_frame_count=len(frames),
            frame_sha256=[hashlib.sha256(frame).hexdigest() for frame in frames],
            exact_duplicate_sample_pairs=duplicate_pairs,
            mean_absolute_frame_difference=sum(differences) / len(differences)
            if differences
            else None,
            freeze_sample_suspect=longest_duplicates >= FREEZE_SAMPLE_PAIRS,
            scene_cut_candidates_seconds=scene_cuts,
        )


def _detect_kind(
    body: bytes, declared: Literal["image", "video", "auto"]
) -> tuple[Literal["image", "video", "unknown"], str]:
    result: tuple[Literal["image", "video", "unknown"], str] = ("unknown", ".bin")
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        result = ("image", ".png")
    elif body.startswith(b"\xff\xd8\xff"):
        result = ("image", ".jpg")
    elif body.startswith((b"GIF87a", b"GIF89a")):
        result = ("image", ".gif")
    elif body.startswith(b"RIFF") and body[8:12] == b"WEBP":
        result = ("image", ".webp")
    elif body[4:8] == b"ftyp":
        result = ("video", ".mp4")
    elif body.startswith(b"\x1a\x45\xdf\xa3"):
        result = ("video", ".webm")
    elif declared == "image":
        result = ("image", ".img")
    elif declared == "video":
        result = ("video", ".video")
    return result


def _json_object(raw: bytes | None, *, array: bool = False) -> Any:
    if raw is None:
        return [] if array else {}
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return [] if array else {}
    if array:
        return value if isinstance(value, list) else []
    return value if isinstance(value, dict) else {}


def _finite_number(value: object, *, maximum: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= maximum else None


def _dimension(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= MAX_SOURCE_DIMENSION else None


def _probe_fields(
    body: object,
) -> tuple[
    tuple[str, float | None] | None,
    list[MediaStream],
    list[MediaTag],
    tuple[int, int] | None,
    bool,
]:
    if not isinstance(body, dict):
        return None, [], [], None, False
    format_value = body.get("format")
    format_body: dict[str, Any] = {}
    if isinstance(format_value, dict):
        format_body = format_value
    format_name = format_body.get("format_name")
    duration = _finite_number(format_body.get("duration"), maximum=86_400)
    container = (
        (format_name[:128], duration)
        if isinstance(format_name, str) and format_name
        else None
    )
    tags = _tags(format_body.get("tags"))
    stream_value = body.get("streams")
    raw_streams: list[Any] = []
    if isinstance(stream_value, list):
        raw_streams = stream_value
    streams: list[MediaStream] = []
    dimensions: tuple[int, int] | None = None
    for index, raw in enumerate(raw_streams[:MAX_STREAMS]):
        if not isinstance(raw, dict):
            continue
        width = _dimension(raw.get("width"))
        height = _dimension(raw.get("height"))
        codec_type = (
            raw.get("codec_type") if isinstance(raw.get("codec_type"), str) else None
        )
        if dimensions is None and codec_type == "video" and width and height:
            dimensions = (width, height)
        streams.append(
            MediaStream(
                index=index,
                codec_type=codec_type[:64] if codec_type else None,
                codec_name=raw["codec_name"][:64]
                if isinstance(raw.get("codec_name"), str)
                else None,
                width=width,
                height=height,
                duration=_finite_number(raw.get("duration"), maximum=86_400),
                frame_rate=raw["avg_frame_rate"][:64]
                if isinstance(raw.get("avg_frame_rate"), str)
                else None,
            )
        )
        tags.extend(_tags(raw.get("tags")))
    return (
        container,
        streams,
        tags[:MAX_TAGS],
        dimensions,
        len(raw_streams) > MAX_STREAMS,
    )


def _exif_fields(body: object) -> list[MediaTag]:
    if not isinstance(body, list):
        return []
    tags: list[MediaTag] = []
    for row in body[:4]:
        if isinstance(row, dict):
            tags.extend(_tags(row))
    return tags[:16]


def _merge_tags(*groups: list[MediaTag], dates_only: bool = False) -> list[MediaTag]:
    merged: dict[tuple[str, str], MediaTag] = {}
    for group in groups:
        for tag in group:
            if dates_only and tag.key not in _DATE_TAG_KEYS:
                continue
            merged.setdefault((tag.key, tag.value), tag)
    return list(merged.values())[:16]


def _gps_present(body: object) -> bool:
    if not isinstance(body, list):
        return False
    for row in body[:4]:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if (
                isinstance(key, str)
                and "GPS" in key.upper()
                and _clean_tag(value) is not None
            ):
                return True
    return False


def _scaled_dimensions(width: int, height: int) -> tuple[int, int]:
    if width <= MAX_ANALYSIS_DIMENSION and height <= MAX_ANALYSIS_DIMENSION:
        return width, height
    scale = min(MAX_ANALYSIS_DIMENSION / width, MAX_ANALYSIS_DIMENSION / height)
    return max(1, int(width * scale)), max(1, int(height * scale))


def _gray_metrics(
    raw: bytes, width: int, height: int
) -> tuple[float, float, float, float]:
    count = len(raw)
    mean = sum(raw) / count
    variance = sum((value - mean) ** 2 for value in raw) / count
    horizontal = [
        abs(raw[row * width + column] - raw[row * width + column - 1])
        for row in range(height)
        for column in range(1, width)
    ]
    vertical = [
        abs(raw[row * width + column] - raw[(row - 1) * width + column])
        for row in range(1, height)
        for column in range(width)
    ]
    return (
        mean,
        variance,
        sum(horizontal) / len(horizontal) if horizontal else 0.0,
        sum(vertical) / len(vertical) if vertical else 0.0,
    )


class _MediaTempDirectory:
    def __enter__(self) -> str:
        import tempfile

        self._directory = tempfile.TemporaryDirectory(prefix="skuba-media-")
        return self._directory.name

    def __exit__(self, *_args: object) -> None:
        self._directory.cleanup()


__all__ = [
    "COMMAND_TIMEOUT_SECONDS",
    "MAX_MEDIA_BYTES",
    "MEDIA_FORENSICS_WARNING",
    "CommandResult",
    "CommandRunner",
    "FetchedMedia",
    "MediaAnalyzer",
    "MediaFetchClient",
    "MediaFetcher",
    "MediaReport",
    "MediaRequest",
    "MediaRequestSchema",
    "MediaSource",
    "SystemCommandRunner",
    "parse_media_manifest",
    "parse_media_request",
]
