"""Moshi voice backend — real-time speech-to-speech integration (Kyutai).

Moshi is a full-duplex speech-to-speech model: it listens and speaks
simultaneously with 160-200ms latency. Unlike traditional pipeline
(STT → LLM → TTS), Moshi processes raw audio to raw audio.

This module provides the foundation for moshi integration:
- ``MoshiConfig``: connection and model configuration
- ``MoshiSession``: a single full-duplex conversation session
- ``MoshiVoiceBackend``: implements the voice backend port

Requires a running moshi server (kyutai-labs/moshi) accessible via
WebSocket. The server handles the Mimi codec and Helium model.

Usage:
    config = MoshiConfig(server_url="ws://localhost:8998")
    backend = MoshiVoiceBackend(config)
    async with backend.session() as session:
        async for audio_chunk in session.converse(audio_input_stream):
            play(audio_chunk)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from vibe.cli.tts.tts_client_port import TTSResult


class MoshiState(Enum):
    """Moshi connection state."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    LISTENING = "listening"
    SPEAKING = "speaking"
    FULL_DUPLEX = "full_duplex"  # Listening and speaking simultaneously


@dataclass
class MoshiConfig:
    """Configuration for the moshi voice backend."""

    server_url: str = "ws://localhost:8998"
    # Audio format expected by moshi (Mimi codec input).
    sample_rate: int = 24000
    channels: int = 1
    # Frame duration in milliseconds for streaming chunks.
    frame_duration_ms: int = 80
    # Reconnect on disconnect.
    auto_reconnect: bool = True
    reconnect_delay_s: float = 1.0


@dataclass
class MoshiAudioFrame:
    """One audio frame exchanged with moshi."""

    data: bytes
    sample_rate: int = 24000
    channels: int = 1
    is_speech: bool = True


class MoshiConnection(Protocol):
    """Pluggable moshi connection (WebSocket, local socket, etc.)."""

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def send_audio(self, frame: MoshiAudioFrame) -> None: ...
    # An async generator, not a coroutine: iterated with `async for`.
    def receive_audio(self) -> AsyncIterator[MoshiAudioFrame]: ...
    @property
    def state(self) -> MoshiState: ...


@dataclass
class MoshiSession:
    """One full-duplex conversation session with moshi."""

    config: MoshiConfig
    connection: MoshiConnection | None = None
    state: MoshiState = MoshiState.DISCONNECTED
    _audio_buffer: list[MoshiAudioFrame] = field(default_factory=list)

    async def connect(self) -> bool:
        """Connect to the moshi server."""
        self.state = MoshiState.CONNECTING
        if self.connection is None:
            self.state = MoshiState.DISCONNECTED
            return False
        try:
            await self.connection.connect()
            self.state = MoshiState.LISTENING
            return True
        except Exception:
            self.state = MoshiState.DISCONNECTED
            return False

    async def disconnect(self) -> None:
        """Disconnect from the moshi server."""
        if self.connection is not None:
            await self.connection.disconnect()
        self.state = MoshiState.DISCONNECTED

    async def send_audio(self, frame: MoshiAudioFrame) -> None:
        """Send an audio frame to moshi (user speaking)."""
        if self.connection is None or self.state == MoshiState.DISCONNECTED:
            return
        await self.connection.send_audio(frame)
        if self.state == MoshiState.SPEAKING:
            self.state = MoshiState.FULL_DUPLEX
        else:
            self.state = MoshiState.LISTENING

    async def receive_audio(self) -> AsyncIterator[MoshiAudioFrame]:
        """Receive audio frames from moshi (agent speaking)."""
        if self.connection is None:
            return
        self.state = MoshiState.SPEAKING
        async for frame in self.connection.receive_audio():
            yield frame
        if self.state == MoshiState.FULL_DUPLEX:
            self.state = MoshiState.LISTENING
        else:
            self.state = MoshiState.LISTENING

    async def converse(
        self, audio_input: AsyncIterator[MoshiAudioFrame]
    ) -> AsyncIterator[MoshiAudioFrame]:
        """Full-duplex conversation: send input, yield output simultaneously."""
        if not await self.connect():
            return

        async def _send() -> None:
            async for frame in audio_input:
                await self.send_audio(frame)

        async def _receive() -> AsyncIterator[MoshiAudioFrame]:
            async for frame in self.receive_audio():
                yield frame

        # Run send and receive concurrently for full-duplex.
        send_task = asyncio.create_task(_send())
        try:
            async for frame in _receive():
                yield frame
        finally:
            send_task.cancel()
            await self.disconnect()


class MoshiVoiceBackend:
    """Voice backend using moshi for real-time speech-to-speech.

    Implements the same port as the existing TTS client, extended with
    full-duplex conversation support.
    """

    def __init__(self, config: MoshiConfig | None = None) -> None:
        self.config = config or MoshiConfig()
        self._session: MoshiSession | None = None

    @property
    def name(self) -> str:
        return "moshi"

    @property
    def supports_full_duplex(self) -> bool:
        return True

    def audio_io(self) -> Any:
        """Microphone input and speaker output for a full-duplex session."""
        from vibe.cli.tts.moshi_audio import MoshiAudioIO

        return MoshiAudioIO(self.config)

    def create_session(self, connection: MoshiConnection | None = None) -> MoshiSession:
        """Create a new conversation session.

        When no connection is provided, a WebSocket connection to the
        configured server URL is created automatically.
        """
        if connection is None:
            connection = WebSocketMoshiConnection(self.config)
        self._session = MoshiSession(config=self.config, connection=connection)
        return self._session

    async def speak(self, text: str) -> TTSResult:
        """Speak text via moshi (text is sent as a control message).

        Note: Moshi is speech-to-speech, not text-to-speech. This method
        is provided for port compatibility. For true moshi usage, use
        ``create_session()`` and ``converse()`` with audio streams.
        """
        # Moshi doesn't accept text input directly. This is a no-op stub.
        # A full integration would use moshi's text-conditioning API.
        return TTSResult(audio_data=b"")

    async def close(self) -> None:
        """Close the backend and any active session."""
        if self._session is not None:
            await self._session.disconnect()
            self._session = None


class WebSocketMoshiConnection:
    """WebSocket connection to a moshi server.

    Uses the ``websockets`` library (already a project dependency).
    The moshi server speaks a binary protocol: audio frames are sent
    as binary WebSocket messages, and audio is received the same way.
    """

    def __init__(self, config: MoshiConfig) -> None:
        self.config = config
        self._ws: Any = None
        self._state: MoshiState = MoshiState.DISCONNECTED

    async def connect(self) -> None:
        """Open the WebSocket connection."""
        try:
            import websockets
        except ImportError:
            raise RuntimeError(
                "websockets package required for moshi. Install with: pip install websockets"
            )
        self._state = MoshiState.CONNECTING
        self._ws = await websockets.connect(
            self.config.server_url,
            max_size=16 * 1024 * 1024,  # 16 MB max frame
            ping_interval=10,
        )
        self._state = MoshiState.LISTENING

    async def disconnect(self) -> None:
        """Close the WebSocket connection."""
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        self._state = MoshiState.DISCONNECTED

    async def send_audio(self, frame: MoshiAudioFrame) -> None:
        """Send an audio frame as a binary WebSocket message."""
        if self._ws is None:
            raise RuntimeError("Not connected")
        await self._ws.send(frame.data)

    async def receive_audio(self) -> AsyncIterator[MoshiAudioFrame]:
        """Receive audio frames from the WebSocket."""
        if self._ws is None:
            raise RuntimeError("Not connected")
        self._state = MoshiState.SPEAKING
        try:
            async for message in self._ws:
                if isinstance(message, bytes):
                    yield MoshiAudioFrame(
                        data=message,
                        sample_rate=self.config.sample_rate,
                        channels=self.config.channels,
                    )
                # Text messages are control/status — skip for now.
        finally:
            self._state = MoshiState.LISTENING

    @property
    def state(self) -> MoshiState:
        return self._state
