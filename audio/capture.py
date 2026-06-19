from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Event
import time
import wave

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from app.state import AudioSettings
from logs.logger import get_logger

try:
    import pyaudiowpatch as pyaudio
except ImportError:  # pragma: no cover - handled at runtime
    pyaudio = None


PA_SAMPLE_WIDTH = 2
PA_FORMAT = None
if pyaudio is not None:
    PA_FORMAT = pyaudio.paInt16


@dataclass
class AudioChunk:
    samples: np.ndarray
    sample_rate: int
    start_time: float
    end_time: float
    rms_level: float


@dataclass
class AudioDeviceOption:
    device_id: str
    name: str


@dataclass
class AudioTestRecordingResult:
    source_name: str
    wav_path: Path
    sample_rate: int
    channels: int
    duration_seconds: float
    rms_level: float
    peak_level: float


@dataclass
class AudioTestPlaybackResult:
    device_name: str
    wav_path: Path
    sample_rate: int
    channels: int
    duration_seconds: float


@dataclass
class _CaptureSource:
    name: str
    device_index: int
    sample_rate: int
    channels: int
    is_loopback: bool


class AudioCaptureWorker(QObject):
    chunk_ready = Signal(object)
    source_ready = Signal(str)
    level_ready = Signal(float)
    status_changed = Signal(str)
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(self, settings: AudioSettings) -> None:
        super().__init__()
        self._logger = get_logger(__name__)
        self._settings = settings
        self._running = False
        self._stop_event = Event()

    @Slot()
    def run(self) -> None:
        if pyaudio is None:
            message = "PyAudioWPatch がインストールされていないため音声取得を開始できません。"
            self.error_occurred.emit(message)
            self.finished.emit()
            return

        self._running = True
        self._stop_event.clear()
        pa = None
        stream = None
        try:
            with pyaudio.PyAudio() as pa_ctx:
                pa = pa_ctx
                capture_mode = (self._settings.capture_source_mode or "loopback").strip().lower()
                source = _resolve_capture_source(pa, capture_mode, self._settings.capture_device_id)
                target_rate = max(8000, int(self._settings.sample_rate))
                chunk_seconds = max(0.5, float(self._settings.chunk_seconds))
                block_seconds = min(0.25, chunk_seconds / 2.0)
                block_frames = max(256, int(source.sample_rate * block_seconds))
                target_chunk_frames = max(1, int(target_rate * chunk_seconds))

                self.source_ready.emit(source.name)
                self.status_changed.emit(f"音声取得開始: {source.name}")
                self._logger.info(
                    "Audio capture started on source=%s index=%s rate=%s channels=%s loopback=%s",
                    source.name,
                    source.device_index,
                    source.sample_rate,
                    source.channels,
                    source.is_loopback,
                )

                stream = pa.open(
                    format=PA_FORMAT,
                    channels=source.channels,
                    rate=source.sample_rate,
                    input=True,
                    input_device_index=source.device_index,
                    frames_per_buffer=block_frames,
                )

                buffer = np.empty(0, dtype=np.float32)
                chunk_index = 0
                while self._running and not self._stop_event.is_set():
                    raw = stream.read(block_frames, exception_on_overflow=False)
                    if self._stop_event.is_set():
                        break
                    mono = _decode_pcm16_mono(raw, source.channels)
                    if mono.size == 0:
                        continue
                    mono = _normalize_pcm16(mono)
                    block_rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
                    block_peak = float(np.max(np.abs(mono))) if mono.size else 0.0
                    self.level_ready.emit(max(block_rms, block_peak))
                    resampled = _resample_mono(mono, source.sample_rate, target_rate)
                    buffer = np.concatenate((buffer, resampled))
                    while buffer.size >= target_chunk_frames and self._running and not self._stop_event.is_set():
                        chunk_samples = buffer[:target_chunk_frames].copy()
                        buffer = buffer[target_chunk_frames:]
                        start_time = chunk_index * chunk_seconds
                        end_time = start_time + (chunk_samples.size / target_rate)
                        rms_level = float(np.sqrt(np.mean(np.square(chunk_samples)))) if chunk_samples.size else 0.0
                        self.chunk_ready.emit(
                            AudioChunk(
                                samples=chunk_samples,
                                sample_rate=target_rate,
                                start_time=start_time,
                                end_time=end_time,
                                rms_level=rms_level,
                            )
                        )
                        chunk_index += 1
                    if self._stop_event.is_set():
                        break
        except Exception as exc:  # pragma: no cover - hardware dependent
            self._logger.exception("Audio capture failed.")
            self.error_occurred.emit(str(exc))
        finally:
            try:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
            except Exception:
                pass
            self._running = False
            self.status_changed.emit("音声取得停止")
            self._logger.info("Audio capture stopped.")
            self.finished.emit()

    @Slot()
    def stop(self) -> None:
        self._running = False
        self._stop_event.set()


class AudioTestWorker(QObject):
    finished = Signal(bool, str, object)
    status_changed = Signal(str)
    level_ready = Signal(float)

    def __init__(
        self,
        *,
        kind: str,
        capture_mode: str,
        capture_device_id: str,
        output_device_id: str,
        sample_rate: int,
        channels: int,
        duration_seconds: float,
        wav_path: Path,
    ) -> None:
        super().__init__()
        self._kind = kind
        self._capture_mode = capture_mode
        self._capture_device_id = capture_device_id
        self._output_device_id = output_device_id
        self._sample_rate = sample_rate
        self._channels = channels
        self._duration_seconds = duration_seconds
        self._wav_path = wav_path

    @Slot()
    def run(self) -> None:
        try:
            if self._kind == "record":
                result = record_test_audio_file(
                    self._capture_mode,
                    self._capture_device_id,
                    self._wav_path,
                    sample_rate=self._sample_rate,
                    channels=self._channels,
                    duration_seconds=self._duration_seconds,
                    level_callback=self.level_ready.emit,
                    status_callback=self.status_changed.emit,
                )
                self.finished.emit(True, "recorded", result)
                return
            if self._kind == "playback":
                result = play_audio_file(
                    self._wav_path,
                    self._output_device_id,
                    status_callback=self.status_changed.emit,
                )
                self.finished.emit(True, "played", result)
                return
            raise RuntimeError("未知の音声テスト要求です。")
        except Exception as exc:
            self.finished.emit(False, str(exc), None)


def probe_audio_input_level(
    capture_mode: str,
    device_id: str,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    duration_seconds: float = 0.5,
) -> tuple[str, float, float]:
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch がインストールされていないため入力テストを実行できません。")

    with pyaudio.PyAudio() as pa:
        source = _resolve_capture_source(pa, (capture_mode or "loopback").strip().lower(), device_id)
        read_frames = max(1, int(source.sample_rate * max(0.2, min(2.0, float(duration_seconds)))))
        block_frames = max(256, min(read_frames, int(source.sample_rate * 0.2)))
        with pa.open(
            format=PA_FORMAT,
            channels=source.channels,
            rate=source.sample_rate,
            input=True,
            input_device_index=source.device_index,
            frames_per_buffer=block_frames,
        ) as stream:
            remaining = read_frames
            blocks: list[np.ndarray] = []
            while remaining > 0:
                frames = min(block_frames, remaining)
                raw = stream.read(frames, exception_on_overflow=False)
                mono = _normalize_pcm16(_decode_pcm16_mono(raw, source.channels))
                if mono.size:
                    blocks.append(mono)
                remaining -= frames

    mono = np.concatenate(blocks) if blocks else np.empty(0, dtype=np.float32)
    if mono.size == 0:
        return source.name, 0.0, 0.0
    rms_level = float(np.sqrt(np.mean(np.square(mono))))
    peak_level = float(np.max(np.abs(mono)))
    return source.name, rms_level, peak_level


def play_test_tone(selected_device_id: str, sample_rate: int = 44100, duration_seconds: float = 0.8) -> str:
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch がインストールされていないためテスト再生を開始できません。")

    tone = _build_test_tone(sample_rate=sample_rate, duration_seconds=duration_seconds)
    with pyaudio.PyAudio() as pa:
        device = _resolve_output_device(pa, selected_device_id)
        play_channels = max(1, min(int(device.get("maxOutputChannels", 2)), 2))
        if play_channels > 1:
            output = np.repeat(tone[:, None], play_channels, axis=1)
        else:
            output = tone[:, None]
        pcm = _float_to_pcm16(output)
        with pa.open(
            format=PA_FORMAT,
            channels=play_channels,
            rate=sample_rate,
            output=True,
            output_device_index=int(device["index"]),
        ) as stream:
            stream.write(pcm)
        return str(device.get("name", ""))


def record_test_audio_file(
    capture_mode: str,
    device_id: str,
    wav_path: Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    duration_seconds: float = 5.0,
    level_callback=None,
    status_callback=None,
) -> AudioTestRecordingResult:
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch がインストールされていないため録音テストを開始できません。")

    duration_seconds = max(1.0, min(10.0, float(duration_seconds)))
    with pyaudio.PyAudio() as pa:
        source = _resolve_capture_source(pa, (capture_mode or "loopback").strip().lower(), device_id)
        block_frames = max(256, int(source.sample_rate * 0.1))
        total_frames = max(1, int(source.sample_rate * duration_seconds))
        if status_callback is not None:
            status_callback(f"録音中... {source.name} / {duration_seconds:.1f}秒")

        raw_blocks: list[bytes] = []
        mono_blocks: list[np.ndarray] = []
        captured_frames = 0
        with pa.open(
            format=PA_FORMAT,
            channels=source.channels,
            rate=source.sample_rate,
            input=True,
            input_device_index=source.device_index,
            frames_per_buffer=block_frames,
        ) as stream:
            while captured_frames < total_frames:
                frames = min(block_frames, total_frames - captured_frames)
                raw = stream.read(frames, exception_on_overflow=False)
                if not raw:
                    continue
                raw_blocks.append(raw)
                mono = _normalize_pcm16(_decode_pcm16_mono(raw, source.channels))
                if mono.size:
                    mono_blocks.append(mono)
                    if level_callback is not None:
                        rms = float(np.sqrt(np.mean(np.square(mono))))
                        level_callback(max(0.0, min(1.0, rms)))
                captured_frames += frames

    mono = np.concatenate(mono_blocks) if mono_blocks else np.empty(0, dtype=np.float32)
    if mono.size == 0:
        raise RuntimeError("録音データが取得できませんでした。")

    raw_pcm = b"".join(raw_blocks)
    rms_level = float(np.sqrt(np.mean(np.square(mono))))
    peak_level = float(np.max(np.abs(mono)))
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    _write_wav_file(wav_path, raw_pcm, source.channels, source.sample_rate)
    if status_callback is not None:
        if rms_level < 1.0e-4:
            status_callback("録音完了: 入力がほぼ無音です。デバイス設定を確認してください。")
        else:
            status_callback("録音完了")
    return AudioTestRecordingResult(
        source_name=source.name,
        wav_path=wav_path,
        sample_rate=source.sample_rate,
        channels=source.channels,
        duration_seconds=mono.size / source.sample_rate,
        rms_level=rms_level,
        peak_level=peak_level,
    )


def play_audio_file(
    wav_path: Path,
    selected_device_id: str,
    *,
    status_callback=None,
) -> AudioTestPlaybackResult:
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch がインストールされていないため再生テストを開始できません。")
    if not wav_path.exists():
        raise FileNotFoundError(f"録音WAVが見つかりません: {wav_path}")

    samples, sample_rate, channels = _read_wav_file(wav_path)
    if samples.size == 0:
        raise RuntimeError("録音WAVが空です。")

    with pyaudio.PyAudio() as pa:
        device = _resolve_output_device(pa, selected_device_id)
        desired_channels = max(1, min(int(device.get("maxOutputChannels", channels)), 2))
        playback = _convert_channel_count(samples, desired_channels)
        pcm = _float_to_pcm16(playback)
        if status_callback is not None:
            status_callback(f"再生中... {device.get('name', '再生デバイス')}")
        with pa.open(
            format=PA_FORMAT,
            channels=desired_channels,
            rate=sample_rate,
            output=True,
            output_device_index=int(device["index"]),
        ) as stream:
            stream.write(pcm)

    duration_seconds = float(samples.shape[0] / sample_rate) if sample_rate else 0.0
    return AudioTestPlaybackResult(
        device_name=str(device.get("name", "再生デバイス")),
        wav_path=wav_path,
        sample_rate=sample_rate,
        channels=channels,
        duration_seconds=duration_seconds,
    )


def list_output_devices() -> list[AudioDeviceOption]:
    if pyaudio is None:
        return []
    with pyaudio.PyAudio() as pa:
        devices = []
        preferred_device_id = None
        try:
            preferred_device_id = _format_device_id(pa.get_default_output_device_info())
        except Exception:
            preferred_device_id = None
        for index in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(index)
            if int(info.get("maxOutputChannels", 0)) <= 0:
                continue
            device_id = f"pa:{index}"
            name = _format_device_name(info, pa)
            devices.append(AudioDeviceOption(device_id=device_id, name=name))
        return _sort_devices(devices, preferred_device_id=preferred_device_id)


def list_capture_devices(capture_mode: str) -> list[AudioDeviceOption]:
    if pyaudio is None:
        return []
    mode = (capture_mode or "loopback").strip().lower()
    with pyaudio.PyAudio() as pa:
        if mode == "microphone":
            devices = []
            default_device_id = None
            try:
                default_device_id = _format_device_id(pa.get_default_input_device_info())
            except Exception:
                default_device_id = None
            for index in range(pa.get_device_count()):
                info = pa.get_device_info_by_index(index)
                if int(info.get("maxInputChannels", 0)) <= 0:
                    continue
                if _is_loopback_device(info):
                    continue
                device_id = f"pa:{index}"
                devices.append(AudioDeviceOption(device_id=device_id, name=_format_device_name(info, pa)))
            return _sort_devices(devices, preferred_device_id=default_device_id)

        devices = []
        default_device_id = None
        try:
            loopback = _default_wasapi_loopback(pa)
            if loopback is not None:
                default_device_id = _format_device_id(loopback)
        except Exception:
            default_device_id = None
        for info in _iter_loopback_devices(pa):
            device_id = f"pa:{int(info['index'])}"
            devices.append(AudioDeviceOption(device_id=device_id, name=_format_device_name(info, pa)))
        return _sort_devices(devices, preferred_device_id=default_device_id)


def default_capture_device_name(capture_mode: str) -> str:
    if pyaudio is None:
        return "既定の取得元"
    mode = (capture_mode or "loopback").strip().lower()
    with pyaudio.PyAudio() as pa:
        try:
            if mode == "microphone":
                return _format_device_name(pa.get_default_input_device_info(), pa)
            loopback = _default_wasapi_loopback(pa)
            if loopback is not None:
                return _format_device_name(loopback, pa)
        except Exception:
            pass
    return "既定の取得元"


def _resolve_capture_source(pa, capture_mode: str, device_id: str) -> _CaptureSource:
    if capture_mode == "microphone":
        info = _resolve_input_device(pa, device_id)
        channels = max(1, min(int(info.get("maxInputChannels", 1)), 2))
        rate = int(float(info.get("defaultSampleRate", 16000)))
        name = _format_device_name(info, pa)
        return _CaptureSource(
            name=name,
            device_index=int(info["index"]),
            sample_rate=rate,
            channels=channels,
            is_loopback=_is_loopback_device(info),
        )

    info = _resolve_loopback_device(pa, device_id)
    channels = max(1, min(int(info.get("maxInputChannels", 2)), 2))
    rate = int(float(info.get("defaultSampleRate", 44100)))
    name = _format_device_name(info, pa)
    return _CaptureSource(
        name=name,
        device_index=int(info["index"]),
        sample_rate=rate,
        channels=channels,
        is_loopback=True,
    )


def _resolve_input_device(pa, device_id: str) -> dict:
    if device_id:
        parsed = _parse_device_id(device_id)
        if parsed is not None:
            info = pa.get_device_info_by_index(parsed)
            if int(info.get("maxInputChannels", 0)) > 0 and not _is_loopback_device(info):
                return info
        for info in _iter_input_devices(pa):
            if device_id == _format_device_id(info):
                return info
            if device_id and device_id.lower() in _format_device_name(info, pa).lower():
                return info
    preferred = _preferred_input_devices(pa)
    if preferred:
        return preferred[0]
    try:
        return pa.get_default_input_device_info()
    except Exception:
        inputs = list(_iter_input_devices(pa))
        if inputs:
            return inputs[0]
        raise RuntimeError("入力デバイスが見つかりません。")


def _resolve_loopback_device(pa, device_id: str) -> dict:
    if device_id:
        parsed = _parse_device_id(device_id)
        if parsed is not None:
            info = pa.get_device_info_by_index(parsed)
            if _is_loopback_device(info):
                return info
            loopback = _get_loopback_analogue(pa, info)
            if loopback is not None:
                return loopback
        for info in _iter_loopback_devices(pa):
            if device_id == _format_device_id(info):
                return info
            if device_id and device_id.lower() in _format_device_name(info, pa).lower():
                return info
    loopback = _default_wasapi_loopback(pa)
    if loopback is not None:
        return loopback
    loopbacks = list(_iter_loopback_devices(pa))
    if loopbacks:
        return loopbacks[0]
    raise RuntimeError("WASAPI loopback デバイスが見つかりません。")


def _resolve_output_device(pa, device_id: str) -> dict:
    if device_id:
        parsed = _parse_device_id(device_id)
        if parsed is not None:
            info = pa.get_device_info_by_index(parsed)
            if int(info.get("maxOutputChannels", 0)) > 0:
                return info
        for info in _iter_output_devices(pa):
            if device_id == _format_device_id(info):
                return info
            if device_id and device_id.lower() in _format_device_name(info, pa).lower():
                return info
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        info = pa.get_device_info_by_index(int(wasapi["defaultOutputDevice"]))
        return info
    except Exception:
        outputs = list(_iter_output_devices(pa))
        if outputs:
            return outputs[0]
        raise RuntimeError("再生デバイスが見つかりません。")


def _preferred_input_devices(pa) -> list[dict]:
    devices = list(_iter_input_devices(pa))
    default_index = None
    try:
        default_index = int(pa.get_default_input_device_info()["index"])
    except Exception:
        default_index = None
    devices.sort(
        key=lambda info: (
            0 if default_index is not None and int(info.get("index", -1)) == default_index else 1,
            _device_score(info),
            _format_device_name(info, pa).lower(),
        )
    )
    return devices


def _iter_input_devices(pa):
    for index in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(index)
        if int(info.get("maxInputChannels", 0)) <= 0:
            continue
        yield info


def _iter_output_devices(pa):
    for index in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(index)
        if int(info.get("maxOutputChannels", 0)) <= 0:
            continue
        yield info


def _iter_loopback_devices(pa):
    try:
        if hasattr(pa, "get_loopback_device_info_generator"):
            yield from pa.get_loopback_device_info_generator()
            return
    except Exception:
        pass
    for info in _iter_input_devices(pa):
        if _is_loopback_device(info):
            yield info


def _default_wasapi_loopback(pa) -> dict | None:
    try:
        if hasattr(pa, "get_default_wasapi_loopback"):
            info = pa.get_default_wasapi_loopback()
            if info is not None:
                return info
    except Exception:
        pass
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_output = pa.get_device_info_by_index(int(wasapi["defaultOutputDevice"]))
    except Exception:
        return None
    if _is_loopback_device(default_output):
        return default_output
    return _get_loopback_analogue(pa, default_output)


def _get_loopback_analogue(pa, device_info: dict) -> dict | None:
    try:
        if hasattr(pa, "get_wasapi_loopback_analogue_by_index"):
            return pa.get_wasapi_loopback_analogue_by_index(int(device_info["index"]))
    except Exception:
        pass
    try:
        if hasattr(pa, "get_wasapi_loopback_analogue_by_dict"):
            return pa.get_wasapi_loopback_analogue_by_dict(device_info)
    except Exception:
        pass
    target_name = str(device_info.get("name", "")).strip()
    for loopback in _iter_loopback_devices(pa):
        if target_name and target_name in str(loopback.get("name", "")):
            return loopback
    return None


def _is_loopback_device(device_info: dict) -> bool:
    return bool(device_info.get("isLoopbackDevice"))


def _device_score(device_info: dict) -> int:
    name = str(device_info.get("name", "")).lower()
    score = 0
    if any(keyword in name for keyword in ("mapper", "virtual", "steam streaming", "oculus", "cable")):
        score += 100
    if "microphone" in name or "マイク" in name:
        score -= 30
    elif "mic" in name:
        score -= 20
    else:
        score += 10
    if any(keyword in name for keyword in ("speaker", "speakers", "output")):
        score += 40
    hostapi_name = _hostapi_name(device_info)
    if "wasapi" not in hostapi_name.lower():
        score += 20
    return score


def _hostapi_name(device_info: dict) -> str:
    hostapi = int(device_info.get("hostapi", -1))
    if pyaudio is None or hostapi < 0:
        return ""
    with pyaudio.PyAudio() as pa:
        try:
            hostapis = pa.get_host_api_info_by_index(hostapi)
        except Exception:
            return ""
        return str(hostapis.get("name", "")).strip()


def _format_device_name(device_info: dict, pa) -> str:
    name = str(device_info.get("name", "")).strip() or "デバイス"
    hostapi_name = ""
    try:
        hostapi_index = int(device_info.get("hostapi", -1))
        if hostapi_index >= 0:
            hostapi_name = str(pa.get_host_api_info_by_index(hostapi_index).get("name", "")).strip()
    except Exception:
        hostapi_name = ""
    if _is_loopback_device(device_info):
        if "loopback" in name.lower():
            if hostapi_name:
                return f"{name} [{hostapi_name}]"
            return name
        suffix = "Loopback"
        if hostapi_name:
            return f"{name} [{hostapi_name} {suffix}]"
        return f"{name} [{suffix}]"
    if hostapi_name:
        return f"{name} [{hostapi_name}]"
    return name


def _sort_devices(devices: list[AudioDeviceOption], preferred_device_id: str | None = None) -> list[AudioDeviceOption]:
    return sorted(
        devices,
        key=lambda item: (
            0 if preferred_device_id and item.device_id == preferred_device_id else 1,
            item.name.lower(),
        ),
    )


def _parse_device_id(device_id: str) -> int | None:
    normalized = (device_id or "").strip()
    if not normalized:
        return None
    if normalized.startswith("pa:"):
        normalized = normalized.split(":", 1)[1]
    try:
        return int(normalized)
    except Exception:
        return None


def _format_device_id(device_info: dict) -> str:
    return f"pa:{int(device_info['index'])}"


def _decode_pcm16_mono(raw: bytes, channels: int) -> np.ndarray:
    if not raw:
        return np.empty(0, dtype=np.float32)
    samples = np.frombuffer(raw, dtype=np.int16)
    if samples.size == 0:
        return np.empty(0, dtype=np.float32)
    if channels > 1:
        frame_count = samples.size // channels
        if frame_count <= 0:
            return np.empty(0, dtype=np.float32)
        samples = samples[: frame_count * channels].reshape(frame_count, channels)
        mono = np.mean(samples.astype(np.float32), axis=1)
    else:
        mono = samples.astype(np.float32)
    return mono


def _normalize_pcm16(samples: np.ndarray) -> np.ndarray:
    if samples.size == 0:
        return np.empty(0, dtype=np.float32)
    return np.asarray(samples, dtype=np.float32) / 32768.0


def _resample_mono(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if samples.size == 0:
        return np.empty(0, dtype=np.float32)
    source_rate = max(1, int(source_rate))
    target_rate = max(1, int(target_rate))
    if source_rate == target_rate:
        return np.asarray(samples, dtype=np.float32)
    source_duration = samples.size / float(source_rate)
    target_size = max(1, int(round(source_duration * target_rate)))
    source_x = np.linspace(0.0, source_duration, num=samples.size, endpoint=False, dtype=np.float32)
    target_x = np.linspace(0.0, source_duration, num=target_size, endpoint=False, dtype=np.float32)
    return np.interp(target_x, source_x, np.asarray(samples, dtype=np.float32)).astype(np.float32)


def _convert_channel_count(samples: np.ndarray, desired_channels: int) -> np.ndarray:
    desired_channels = max(1, int(desired_channels))
    if samples.ndim == 1:
        mono = samples.astype(np.float32, copy=False)
        if desired_channels == 1:
            return mono[:, None]
        return np.repeat(mono[:, None], desired_channels, axis=1)

    current_channels = int(samples.shape[1])
    if current_channels == desired_channels:
        return samples.astype(np.float32, copy=False)
    if desired_channels == 1:
        return np.mean(samples, axis=1, dtype=np.float32)[:, None]
    if current_channels > desired_channels:
        return samples[:, :desired_channels].astype(np.float32, copy=False)
    pad = np.repeat(samples[:, -1:], desired_channels - current_channels, axis=1)
    return np.concatenate([samples, pad], axis=1).astype(np.float32, copy=False)


def _float_to_pcm16(samples: np.ndarray) -> bytes:
    pcm = np.clip(samples, -1.0, 1.0)
    return (pcm * 32767.0).astype(np.int16).tobytes()


def _build_test_tone(sample_rate: int, duration_seconds: float) -> np.ndarray:
    duration_seconds = max(0.2, min(2.0, float(duration_seconds)))
    sample_rate = max(8000, int(sample_rate))
    frames = max(1, int(sample_rate * duration_seconds))
    t = np.linspace(0.0, duration_seconds, num=frames, endpoint=False, dtype=np.float32)
    envelope = np.linspace(0.0, 1.0, num=min(128, frames), endpoint=False, dtype=np.float32)
    tone = (0.18 * np.sin(2.0 * np.pi * 880.0 * t)).astype(np.float32, copy=False)
    if envelope.size:
        tone[: envelope.size] *= envelope
        tone[-envelope.size :] *= envelope[::-1]
    return tone.astype(np.float32, copy=False)


def _write_wav_file(path: Path, pcm_bytes: bytes, channels: int, sample_rate: int) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(max(1, int(channels)))
        wav_file.setsampwidth(PA_SAMPLE_WIDTH)
        wav_file.setframerate(max(1, int(sample_rate)))
        wav_file.writeframes(pcm_bytes)


def _read_wav_file(path: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(path), "rb") as wav_file:
        channels = wav_file.getnchannels()
        sample_rate = wav_file.getframerate()
        frames = wav_file.getnframes()
        raw = wav_file.readframes(frames)
    if not raw:
        return np.empty(0, dtype=np.float32), sample_rate, channels
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        frame_count = samples.size // channels
        samples = samples[: frame_count * channels].reshape(frame_count, channels)
    return samples.astype(np.float32, copy=False), sample_rate, channels
