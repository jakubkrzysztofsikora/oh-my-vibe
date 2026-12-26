from __future__ import annotations

from vibe.app_server.config import AudioProviderView, TTSModelConfigView
from vibe.cli.audio_request_metadata import RequestMetadataGetter
from vibe.cli.tts.mistral_tts_client import MistralTTSClient
from vibe.cli.tts.moshi_backend import MoshiConfig, MoshiVoiceBackend
from vibe.cli.tts.tts_client_port import TTSClientPort
from vibe.core.platform_auth import PlatformCredentialProvider


def make_tts_client(
    provider: AudioProviderView,
    model: TTSModelConfigView,
    metadata_getter: RequestMetadataGetter | None = None,
    credentials: PlatformCredentialProvider | None = None,
) -> TTSClientPort:
    if provider.client == "moshi":
        config = MoshiConfig(server_url=provider.api_base)
        return MoshiVoiceBackend(config)
    return MistralTTSClient(
        provider=provider,
        model=model,
        metadata_getter=metadata_getter,
        credentials=credentials,
    )
