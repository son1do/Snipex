from __future__ import annotations

import collections
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np


@dataclass(frozen=True)
class LoopbackDeviceInfo:
    index: int
    name: str
    sample_rate: int
    channels: int  # Native device input channel count

    @property
    def output_channels(self) -> int:
        return 1 if self.channels == 1 else 2


def get_wasapi_loopback_info() -> LoopbackDeviceInfo | None:
    """Return the default Windows WASAPI loopback device info, or None if unavailable."""
    try:
        import pyaudiowpatch as pyaudio
    except Exception:
        return None

    pa = None
    try:
        pa = pyaudio.PyAudio()
        dev = pa.get_default_wasapi_loopback()
        if not dev:
            return None
        return LoopbackDeviceInfo(
            index=int(dev["index"]),
            name=str(dev.get("name", "WASAPI Loopback")),
            sample_rate=max(8000, int(round(float(dev.get("defaultSampleRate", 48000))))),
            channels=max(1, int(dev.get("maxInputChannels", 2))),
        )
    except Exception:
        return None
    finally:
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass


class _WasapiLoopbackBase:
    """Paced WASAPI loopback reader that emits continuous s16le PCM (inserting silence when idle)."""

    def __init__(self, device: LoopbackDeviceInfo) -> None:
        self.device = device
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._pa = None
        self._stream = None
        self._buf = bytearray()
        self._buf_lock = threading.Lock()
        self._chunk_ms = 20
        self._out_channels = self.device.output_channels
        self._bytes_per_sample = 2 * self._out_channels
        self._chunk_frames = max(64, int(self.device.sample_rate * self._chunk_ms / 1000))
        self._chunk_bytes = self._chunk_frames * self._bytes_per_sample
        self._silence = b"\x00" * self._chunk_bytes
        self._max_buffer_bytes = self._chunk_bytes * 25  # cap latency at ~500ms

    def _downmix_if_needed(self, in_data: bytes) -> bytes:
        if self.device.channels <= 2:
            return in_data
        arr = np.frombuffer(in_data, dtype=np.int16)
        usable = (arr.size // self.device.channels) * self.device.channels
        if usable <= 0:
            return b""
        stereo = arr[:usable].reshape(-1, self.device.channels)[:, :2]
        return np.ascontiguousarray(stereo).tobytes()

    def _on_audio_data(self, in_data, _frame_count, _time_info, _status):
        import pyaudiowpatch as pyaudio

        if in_data and not self._stop_event.is_set():
            pcm = self._downmix_if_needed(in_data)
            if pcm:
                with self._buf_lock:
                    self._buf.extend(pcm)
                    if len(self._buf) > self._max_buffer_bytes:
                        del self._buf[: len(self._buf) - self._max_buffer_bytes]
        return (None, pyaudio.paContinue)

    def _open_stream(self) -> bool:
        try:
            import pyaudiowpatch as pyaudio

            self._pa = pyaudio.PyAudio()
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=self.device.channels,
                rate=self.device.sample_rate,
                frames_per_buffer=self._chunk_frames,
                input=True,
                input_device_index=self.device.index,
                stream_callback=self._on_audio_data,
            )
            self._stream.start_stream()
            return True
        except Exception:
            self._close_stream()
            return False

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def _pop_paced_chunk(self) -> bytes:
        with self._buf_lock:
            if len(self._buf) >= self._chunk_bytes:
                chunk = bytes(self._buf[: self._chunk_bytes])
                del self._buf[: self._chunk_bytes]
                return chunk
            if self._buf:
                rem = bytes(self._buf)
                self._buf.clear()
                return rem + b"\x00" * (self._chunk_bytes - len(rem))
        return self._silence


class WasapiLoopbackPipeFeeder(_WasapiLoopbackBase):
    """Continuously feeds s16le PCM from Windows WASAPI loopback into an ffmpeg stdin pipe."""

    def __init__(self, device: LoopbackDeviceInfo, pipe: BinaryIO) -> None:
        super().__init__(device)
        self._pipe = pipe

    def start(self) -> bool:
        if not self._open_stream():
            return False
        self._thread = threading.Thread(target=self._run, name="SnipexWasapiPipe", daemon=True)
        self._thread.start()
        return True

    def _run(self) -> None:
        interval = self._chunk_ms / 1000.0
        next_tick = time.perf_counter()
        try:
            while not self._stop_event.is_set():
                chunk = self._pop_paced_chunk()
                try:
                    self._pipe.write(chunk)
                    self._pipe.flush()
                except (BrokenPipeError, OSError, ValueError):
                    break
                next_tick += interval
                sleep_for = next_tick - time.perf_counter()
                if sleep_for > 0:
                    self._stop_event.wait(sleep_for)
                elif sleep_for < -0.5:
                    next_tick = time.perf_counter()
        finally:
            self._close_stream()
            try:
                self._pipe.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._close_stream()


class WasapiLoopbackWavRecorder(_WasapiLoopbackBase):
    """Records Windows WASAPI loopback audio into a temporary WAV file for short MP4 recordings."""

    def __init__(self, device: LoopbackDeviceInfo, wav_path: Path) -> None:
        super().__init__(device)
        self.wav_path = wav_path
        self._chunks: collections.deque[bytes] = collections.deque()

    def start(self) -> bool:
        if not self._open_stream():
            return False
        self._thread = threading.Thread(target=self._run, name="SnipexWasapiWav", daemon=True)
        self._thread.start()
        return True

    def _run(self) -> None:
        interval = self._chunk_ms / 1000.0
        next_tick = time.perf_counter()
        try:
            self.wav_path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(self.wav_path), "wb") as wf:
                wf.setnchannels(self._out_channels)
                wf.setsampwidth(2)  # 16-bit PCM
                wf.setframerate(self.device.sample_rate)
                while not self._stop_event.is_set():
                    wf.writeframes(self._pop_paced_chunk())
                    next_tick += interval
                    sleep_for = next_tick - time.perf_counter()
                    if sleep_for > 0:
                        self._stop_event.wait(sleep_for)
                    elif sleep_for < -0.5:
                        next_tick = time.perf_counter()
        except Exception:
            pass
        finally:
            self._close_stream()

    def stop(self) -> Path | None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._close_stream()
        if self.wav_path.exists() and self.wav_path.stat().st_size > 128:
            return self.wav_path
        return None
