from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import json

import httpx2
from mcp.client import ClientSession
from mcp.client._memory import InMemoryTransport
import pytest

from vibe.app_server.skuba_factcheck._config import FactcheckConfig
from vibe.app_server.skuba_factcheck._contracts import FactcheckError
from vibe.app_server.skuba_factcheck._media import (
    FFMPEG,
    FFPROBE,
    MAX_MEDIA_BYTES,
    MAX_VIDEO_FRAME_HEIGHT,
    MAX_VIDEO_FRAME_WIDTH,
    CommandResult,
    FetchedMedia,
    MediaAnalyzer,
    MediaFetchClient,
    MediaRequest,
    MediaSource,
    SystemCommandRunner,
    _tool_path,
    parse_media_manifest,
    parse_media_request,
)
from vibe.app_server.skuba_factcheck._server import create_server
from vibe.app_server.web_tools._ssrf import DnsResolver

MEDIA_URL = "https://cdn.media.example/image.png"
SECRET_URL = "https://user:do-not-echo@cdn.media.example/image.png"


async def public_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


async def private_resolver(_host: str, _port: int) -> list[str]:
    return ["10.0.0.8"]


def manifest(*rows: dict[str, str]) -> str:
    return json.dumps({"version": 1, "media": list(rows)})


def source(kind: str = "auto") -> MediaSource:
    return MediaSource(media_id="media-1", url=MEDIA_URL, kind=kind)  # type: ignore[arg-type]


class FakeRunner:
    def __init__(
        self, handler: Callable[[tuple[str, ...]], CommandResult | FactcheckError]
    ) -> None:
        self.handler = handler
        self.calls: list[tuple[str, ...]] = []

    async def run(
        self,
        argv: tuple[str, ...],
        *,
        timeout_seconds: float,
        stdout_limit: int,
        stderr_limit: int,
    ) -> CommandResult:
        assert 0 < timeout_seconds <= 10
        assert stdout_limit > 0
        assert stderr_limit > 0
        self.calls.append(argv)
        result = self.handler(argv)
        if isinstance(result, FactcheckError):
            raise result
        return result


class FakeFetcher:
    def __init__(self, body: bytes = b"fixture") -> None:
        self.body = body
        self.calls: list[MediaSource] = []

    async def fetch(self, source: MediaSource) -> FetchedMedia:
        self.calls.append(source)
        return FetchedMedia(body=self.body, content_type="image/png", redirect_count=0)


class FakeProcess:
    def __init__(
        self,
        *,
        kill_lookup_error: bool = False,
        kill_error: OSError | None = None,
        eof: bool = False,
        hang_wait: bool = False,
    ) -> None:
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        if eof:
            self.stdout.feed_eof()
            self.stderr.feed_eof()
        self.returncode: int | None = None
        self.kill_lookup_error = kill_lookup_error
        self.kill_error = kill_error
        self.hang_wait = hang_wait
        self.kill_calls = 0
        self.wait_calls = 0

    def kill(self) -> None:
        self.kill_calls += 1
        if self.kill_lookup_error:
            raise ProcessLookupError
        if self.kill_error is not None:
            raise self.kill_error
        self.returncode = -9

    async def wait(self) -> int:
        self.wait_calls += 1
        if self.hang_wait and self.returncode is None:
            await asyncio.Future()
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def image_runner() -> FakeRunner:
    def handler(argv: tuple[str, ...]) -> CommandResult:
        if argv[0] == FFPROBE:
            return CommandResult(
                stdout=json.dumps({
                    "format": {
                        "format_name": "png",
                        "duration": "1.5",
                        "tags": {
                            "creation_time": "2026-01-02T03:04:05Z",
                            "encoder": "FixtureEncoder",
                        },
                    },
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "codec_name": "png",
                            "width": 2,
                            "height": 2,
                            "avg_frame_rate": "1/1",
                        }
                    ],
                }).encode(),
                stderr=b"",
            )
        if argv[0].endswith("exiftool"):
            return CommandResult(
                stdout=json.dumps([
                    {
                        "Software": "FixtureGenerator",
                        "DateTimeOriginal": "2026:01:02 03:04:05",
                        "GPSLatitude": "51.123456",
                    }
                ]).encode(),
                stderr=b"",
            )
        assert argv[0] == FFMPEG
        if "mjpeg" in argv:
            return CommandResult(stdout=b"recompressed-jpeg", stderr=b"")
        input_path = argv[argv.index("-i") + 1]
        raw = (
            bytes([0, 10, 20, 40])
            if input_path.endswith("ela.jpg")
            else bytes([0, 10, 20, 30])
        )
        return CommandResult(stdout=raw, stderr=b"")

    return FakeRunner(handler)


def test_media_request_and_manifest_are_opaque_and_strict() -> None:
    assert parse_media_request({"media_id": "media-1"}).media_id == "media-1"
    parsed = parse_media_manifest(
        manifest({"media_id": "media-1", "url": MEDIA_URL, "kind": "image"})
    )
    assert parsed["media-1"] == source("image")
    for raw in [
        {"media_id": MEDIA_URL},
        {"media_id": "../secret"},
        {"media_id": "media-1", "url": MEDIA_URL},
        {"media_id": "media-1", "path": "/tmp/input.png"},
    ]:
        with pytest.raises(FactcheckError):
            parse_media_request(raw)


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.media.example/image.png",
        "https://cdn.media.example:444/image.png",
        SECRET_URL,
        f"{MEDIA_URL}?access_token=do-not-echo",
        f"{MEDIA_URL}#fragment",
    ],
)
def test_manifest_rejects_unsafe_urls_without_echoing_secrets(url: str) -> None:
    with pytest.raises(FactcheckError) as caught:
        parse_media_manifest(
            manifest({"media_id": "media-1", "url": url, "kind": "auto"})
        )
    assert caught.value.code == "configuration_error"
    assert "do-not-echo" not in str(caught.value)


def test_manifest_rejects_duplicates_bad_shapes_and_excess_entries() -> None:
    row = {"media_id": "media-1", "url": MEDIA_URL, "kind": "auto"}
    for raw in [
        "not-json",
        json.dumps({"version": 2, "media": []}),
        json.dumps({"version": True, "media": []}),
        json.dumps({"version": 1.0, "media": []}),
        json.dumps({"version": "1", "media": []}),
        manifest(row, row),
        manifest(*[dict(row, media_id=f"media-{index}") for index in range(13)]),
    ]:
        with pytest.raises(FactcheckError) as caught:
            parse_media_manifest(raw)
        assert caught.value.code in {"configuration_error", "invalid_request"}


def test_manifest_rejects_non_string_kind_without_echoing_it() -> None:
    raw = json.dumps({
        "version": 1,
        "media": [{"media_id": "media-1", "url": MEDIA_URL, "kind": ["do-not-echo"]}],
    })
    with pytest.raises(FactcheckError) as caught:
        parse_media_manifest(raw)
    assert caught.value.code == "configuration_error"
    assert "do-not-echo" not in str(caught.value)


@pytest.mark.asyncio
async def test_command_runner_cleans_up_on_cancellation_and_exit_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(kill_lookup_error=True)

    async def create_process(*_argv: str, **_kwargs: object) -> FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_process)
    task = asyncio.create_task(
        SystemCommandRunner().run(
            ("fixture-tool",), timeout_seconds=30, stdout_limit=1024, stderr_limit=1024
        )
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.kill_calls == 1
    assert process.wait_calls >= 1


@pytest.mark.asyncio
async def test_command_runner_cleans_up_on_unexpected_stream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess()
    process.stdout.set_exception(OSError("fixture stream failure"))

    async def create_process(*_argv: str, **_kwargs: object) -> FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_process)
    with pytest.raises(OSError, match="fixture stream failure"):
        await SystemCommandRunner().run(
            ("fixture-tool",), timeout_seconds=30, stdout_limit=1024, stderr_limit=1024
        )

    assert process.kill_calls == 1
    assert process.wait_calls >= 1


@pytest.mark.asyncio
async def test_command_runner_timeout_includes_process_exit_after_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(eof=True, hang_wait=True)

    async def create_process(*_argv: str, **_kwargs: object) -> FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_process)
    with pytest.raises(FactcheckError) as caught:
        await SystemCommandRunner().run(
            ("fixture-tool",),
            timeout_seconds=0.01,
            stdout_limit=1024,
            stderr_limit=1024,
        )

    assert caught.value.code == "tool_timeout"
    assert process.kill_calls == 1
    assert process.wait_calls >= 1


@pytest.mark.asyncio
async def test_command_runner_kill_error_does_not_mask_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(kill_error=PermissionError("fixture kill refusal"))

    async def create_process(*_argv: str, **_kwargs: object) -> FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_process)
    with pytest.raises(FactcheckError) as caught:
        await SystemCommandRunner().run(
            ("fixture-tool",),
            timeout_seconds=0.01,
            stdout_limit=1024,
            stderr_limit=1024,
        )

    assert caught.value.code == "tool_timeout"
    assert process.kill_calls == 1
    assert process.wait_calls >= 1


def test_media_tool_paths_are_configurable_and_validated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKUBA_FFPROBE", "/usr/bin/ffprobe")
    assert (
        _tool_path("SKUBA_FFPROBE", "/opt/homebrew/bin/ffprobe") == "/usr/bin/ffprobe"
    )
    monkeypatch.setenv("SKUBA_FFPROBE", "relative-ffprobe")
    with pytest.raises(FactcheckError) as caught:
        _tool_path("SKUBA_FFPROBE", "/opt/homebrew/bin/ffprobe")
    assert caught.value.code == "configuration_error"
    assert "relative-ffprobe" not in str(caught.value)


def test_media_config_reads_allowlist_and_hides_manifest_from_repr() -> None:
    raw_manifest = manifest({"media_id": "media-1", "url": MEDIA_URL, "kind": "image"})
    config = FactcheckConfig.from_env({
        "SKUBA_MEDIA_ALLOWED_HOSTS": "**.media.example",
        "SKUBA_MEDIA_MANIFEST_JSON": raw_manifest,
    })
    assert config.media_allowed_hosts == ("**.media.example",)
    assert config.media_manifest_json == raw_manifest
    assert MEDIA_URL not in repr(config)


@pytest.mark.asyncio
async def test_image_report_has_deterministic_metrics_and_no_url_gps_or_verdict() -> (
    None
):
    body = b"\x89PNG\r\n\x1a\nfixture-c2pa-marker"
    analyzer = MediaAnalyzer(
        manifest_json=manifest({
            "media_id": "media-1",
            "url": MEDIA_URL,
            "kind": "auto",
        }),
        allowed_hosts=("**.media.example",),
        fetcher=FakeFetcher(body),
        runner=image_runner(),
    )
    report = await analyzer.analyze(MediaRequest(media_id="media-1"))

    assert report.usage == "deterministic_signals_only"
    assert report.sha256 == hashlib.sha256(body).hexdigest()
    assert report.detected_kind == "image"
    assert report.container_format == "png"
    assert report.container_duration_seconds == 1.5
    assert report.image is not None
    assert report.image.analysis_width == 2
    assert report.image.analysis_height == 2
    assert report.image.mean_luma == 15
    assert report.image.luma_variance == 125
    assert report.image.horizontal_mean_absolute_difference == 10
    assert report.image.vertical_mean_absolute_difference == 20
    assert report.image.ela_mean_absolute_difference == 2.5
    assert report.gps_metadata_present is True
    assert report.provenance.manifest_marker_present is True
    assert report.provenance.validation_status == "unavailable"
    assert report.provenance.ai_verdict == "not_assessed"
    assert {tag.key for tag in report.generator_fields} >= {"Software", "encoder"}
    assert {tag.key for tag in report.timestamps} >= {
        "creation_time",
        "DateTimeOriginal",
    }
    serialized = report.model_dump_json()
    assert MEDIA_URL not in serialized
    assert "51.123456" not in serialized
    assert "/tmp/" not in serialized
    assert "skuba-media-" not in serialized


@pytest.mark.asyncio
async def test_huge_ffprobe_integer_is_a_missing_number_not_raw_overflow() -> None:
    baseline = image_runner()

    def handler(argv: tuple[str, ...]) -> CommandResult | FactcheckError:
        if argv[0] == FFPROBE:
            return CommandResult(
                stdout=json.dumps({
                    "format": {"format_name": "png", "duration": 10**400},
                    "streams": [],
                }).encode(),
                stderr=b"",
            )
        return baseline.handler(argv)

    analyzer = MediaAnalyzer(
        manifest_json=manifest({
            "media_id": "media-1",
            "url": MEDIA_URL,
            "kind": "image",
        }),
        allowed_hosts=("**.media.example",),
        fetcher=FakeFetcher(b"\x89PNG\r\n\x1a\nfixture"),
        runner=FakeRunner(handler),
    )
    report = await analyzer.analyze(MediaRequest(media_id="media-1"))

    assert report.container_duration_seconds is None
    assert report.image is None


@pytest.mark.asyncio
async def test_media_tool_succeeds_through_real_mcp_transport_with_fixtures() -> None:
    body = b"\x89PNG\r\n\x1a\nfixture-c2pa-marker"
    analyzer = MediaAnalyzer(
        manifest_json=manifest({
            "media_id": "media-1",
            "url": MEDIA_URL,
            "kind": "auto",
        }),
        allowed_hosts=("**.media.example",),
        fetcher=FakeFetcher(body),
        runner=image_runner(),
    )
    server = create_server(media_analyzer=analyzer, enabled=True)
    transport = InMemoryTransport(server, raise_exceptions=True)
    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            listed = await session.list_tools()
            result = await session.call_tool(
                "skuba_media_forensics", {"request": {"media_id": "media-1"}}
            )

    assert "skuba_media_forensics" in {tool.name for tool in listed.tools}
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["usage"] == "deterministic_signals_only"
    assert result.structured_content["sha256"] == hashlib.sha256(body).hexdigest()
    assert result.structured_content["provenance"]["validation_status"] == "unavailable"
    assert MEDIA_URL not in json.dumps(result.structured_content)


@pytest.mark.asyncio
async def test_unavailable_tools_and_c2pa_validator_are_explicit_not_invented() -> None:
    def unavailable(_argv: tuple[str, ...]) -> FactcheckError:
        return FactcheckError("tool_unavailable", "unavailable")

    analyzer = MediaAnalyzer(
        manifest_json=manifest({
            "media_id": "media-1",
            "url": MEDIA_URL,
            "kind": "image",
        }),
        allowed_hosts=("**.media.example",),
        fetcher=FakeFetcher(b"\x89PNG\r\n\x1a\nfixture"),
        runner=FakeRunner(unavailable),
    )
    report = await analyzer.analyze(MediaRequest(media_id="media-1"))

    assert report.metadata_status == "unavailable"
    assert report.image is None
    assert report.provenance.validation_status == "unavailable"
    assert report.provenance.ai_verdict == "not_assessed"
    assert report.tools
    assert all(tool.status == "unavailable" for tool in report.tools)


@pytest.mark.asyncio
async def test_video_report_marks_sampled_duplicates_freeze_and_scene_candidates() -> (
    None
):
    frame_size = MAX_VIDEO_FRAME_WIDTH * MAX_VIDEO_FRAME_HEIGHT

    def handler(argv: tuple[str, ...]) -> CommandResult:
        if argv[0] == FFPROBE:
            return CommandResult(
                stdout=json.dumps({
                    "format": {
                        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                        "duration": "20",
                    },
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": 320,
                            "height": 180,
                            "duration": "20",
                        }
                    ],
                }).encode(),
                stderr=b"",
            )
        if argv[0].endswith("exiftool"):
            return CommandResult(stdout=b"[]", stderr=b"")
        assert argv[0] == FFMPEG
        if any("thumbnail=n=12" in argument for argument in argv):
            return CommandResult(stdout=bytes(frame_size * 3), stderr=b"")
        assert any("showinfo" in argument for argument in argv)
        return CommandResult(
            stdout=b"", stderr=b"frame=1 pts_time:1.25\nframe=2 pts_time:4.5\n"
        )

    analyzer = MediaAnalyzer(
        manifest_json=manifest({
            "media_id": "media-1",
            "url": MEDIA_URL,
            "kind": "video",
        }),
        allowed_hosts=("**.media.example",),
        fetcher=FakeFetcher(b"\x00\x00\x00\x18ftypmp42fixture-c2ma"),
        runner=FakeRunner(handler),
    )
    report = await analyzer.analyze(MediaRequest(media_id="media-1"))

    assert report.detected_kind == "video"
    assert report.image is None
    assert report.video is not None
    assert report.video.sampled_frame_count == 3
    assert report.video.exact_duplicate_sample_pairs == 2
    assert report.video.mean_absolute_frame_difference == 0
    assert report.video.freeze_sample_suspect is True
    assert report.video.scene_cut_candidates_seconds == [1.25, 4.5]
    assert len(set(report.video.frame_sha256)) == 1
    assert report.provenance.manifest_marker_present is True
    assert report.provenance.validation_status == "unavailable"


@pytest.mark.asyncio
async def test_unknown_media_id_fails_before_fetch() -> None:
    fetcher = FakeFetcher()
    analyzer = MediaAnalyzer(
        manifest_json=None,
        allowed_hosts=("**.media.example",),
        fetcher=fetcher,
        runner=image_runner(),
    )
    with pytest.raises(FactcheckError) as caught:
        await analyzer.analyze(MediaRequest(media_id="missing"))
    assert caught.value.code == "media_not_found"
    assert fetcher.calls == []


def media_fetch_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    resolver: DnsResolver = public_resolver,
) -> MediaFetchClient:
    return MediaFetchClient(
        allowed_hosts=("**.media.example",),
        timeout_seconds=5,
        resolver=resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_media_fetch_is_credentialess_and_revalidates_redirects() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path == "/start":
            return httpx2.Response(302, headers={"location": "/final"})
        return httpx2.Response(
            200, headers={"content-type": "image/png"}, content=b"png-fixture"
        )

    result = await media_fetch_client(handler).fetch(
        MediaSource("media-1", "https://cdn.media.example/start", "image")
    )
    assert result.body == b"png-fixture"
    assert result.redirect_count == 1
    assert len(requests) == 2
    for request in requests:
        assert request.method == "GET"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert request.headers["accept-encoding"] == "identity"


@pytest.mark.asyncio
async def test_media_fetch_rejects_nonallowlisted_redirect_and_private_dns() -> None:
    calls = 0

    def redirect(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(
            302, headers={"location": "https://attacker.example/media"}
        )

    with pytest.raises(FactcheckError) as caught:
        await media_fetch_client(redirect).fetch(source("image"))
    assert caught.value.code == "host_not_allowed"
    assert calls == 1

    with pytest.raises(FactcheckError) as caught:
        await media_fetch_client(redirect, resolver=private_resolver).fetch(
            source("image")
        )
    assert caught.value.code == "endpoint_refused"
    assert calls == 1


@pytest.mark.asyncio
async def test_media_fetch_rejects_declared_oversize_before_body_acceptance() -> None:
    def oversized(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={
                "content-type": "video/mp4",
                "content-length": str(MAX_MEDIA_BYTES + 1),
            },
            content=b"small",
        )

    with pytest.raises(FactcheckError) as caught:
        await media_fetch_client(oversized).fetch(source("video"))
    assert caught.value.code == "response_too_large"
