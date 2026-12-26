"""Microphone capture and speaker playback for the moshi voice backend.

``sounddevice`` is optional: importing this module never loads it, and
``MoshiAudioIO.open`` returns False when no audio backend or device is
available, so the rest of the voice stack keeps working without one.
"""

from __future__ import annotations

import asyncio
from typing import Any

from vibe.cli.tts.moshi_backend import MoshiAudioFrame, MoshiConfig


class MoshiAudioIO:
    """One microphone input and one speaker output at moshi's audio format.

    ``read_frame`` hands out the frames the microphone captured, at the size
    moshi's ``frame_duration_ms`` asks for; ``write_frame`` plays a frame the
    server sent back. Both streams run on the audio thread and never block the
    event loop.
    """

    def __init__(self, config: MoshiConfig) -> None:
        self.config = config
        self._input: Any = None
        self._output: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._frames: asyncio.Queue[MoshiAudioFrame] = asyncio.Queue()
        self._block = max(
            1,
            config.sample_rate * config.frame_duration_ms // 1000,
        )

    @property
    def is_open(self) -> bool:
        return self._input is not None and self._output is not None

    def open(self) -> bool:
        """Open the microphone and the speaker; False when unavailable."""
        if self.is_open:
            return True
        try:
            import sounddevice  # pyright: ignore[reportMissingImports]
        except (ImportError, OSError):
            return False
        self._loop = asyncio.get_running_loop()
        try:
            self._input = sounddevice.RawInputStream(
                samplerate=self.config.sample_rate,
                channels=self.config.channels,
                dtype="int16",
                blocksize=self._block,
                callback=self._on_input,
            )
            self._output = sounddevice.RawOutputStream(
                samplerate=self.config.sample_rate,
                channels=self.config.channels,
                dtype="int16",
                blocksize=self._block,
            )
            self._input.start()
            self._output.start()
        except Exception:
            self.close()
            return False
        return True

    def _on_input(
        self,
        indata: Any,
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        if self._loop is None:
            return
        frame = MoshiAudioFrame(
            data=bytes(indata),
            sample_rate=self.config.sample_rate,
            channels=self.config.channels,
        )
        self._loop.call_soon_threadsafe(self._frames.put_nowait, frame)

    async def read_frame(self, timeout: float = 0.5) -> MoshiAudioFrame | None:
        """The next captured frame, or None when none arrived in time."""
        try:
            return await asyncio.wait_for(self._frames.get(), timeout)
        except TimeoutError:
            return None

    def write_frame(self, frame: MoshiAudioFrame) -> None:
        """Play one frame the moshi server sent back."""
        if self._output is not None:
            self._output.write(frame.data)

    def close(self) -> None:
        for stream in (self._input, self._output):
            if stream is None:
                continue
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._input = None
        self._output = None
