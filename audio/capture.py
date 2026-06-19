from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Event
import sys
import wave

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from app.state import AudioSettings
from logs.logger import get_logger

try:
    import soundcard as sc
    try:
        from soundcard import mediafoundation as sc_mediafoundation
    except Exception:  # pragma: no cover - backend availability depends on platform
        sc_mediafoundation = None
except ImportError:  # pragma: no cover - handled at runtime
    sc = None
    sc_mediafoundation = None

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - handled at runtime
    sd = None

if sc_mediafoundation is not None and hasattr(sc_mediafoundation, "numpy"):
    # soundcard's Windows backend still uses numpy.fromstring for binary audio buffers.
    # NumPy 2 removes that binary mode, so redirect the backend to frombuffer.
    sc_mediafoundation.numpy.fromstring = np.frombuffer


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


class _SoundDeviceRecorderSession:
    def __init__(self, device: int | str | None, samplerate: int, channels: int) -> None:
        self._device = device
        self._samplerate = samplerate
        self._channels = channels
        self._stream = None

    def __enter__(self) -> "_SoundDeviceRecorderSession":
        if sd is None:
            raise RuntimeError("sounddevice がインストールされていません。")
        extra_settings = None
        if self._device is not None:
            try:
                device_info = sd.query_devices(self._device, kind="input")
                if _is_wasapi_hostapi(int(device_info.get("hostapi", -1))):
                    extra_settings = sd.WasapiSettings(auto_convert=True)
            except Exception:
                extra_settings = None
        self._stream = sd.InputStream(
            device=self._device,
            samplerate=self._samplerate,
            channels=self._channels,
            dtype="float32",
            extra_settings=extra_settings,
        )
        self._stream.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._stream is not None:
            self._stream.__exit__(exc_type, exc, tb)
            self._stream = None

    def record(self, numframes: int) -> np.ndarray:
        if self._stream is None:
            raise RuntimeError("sounddevice ストリームが開始されていません。")
        data, _overflowed = self._stream.read(numframes)
        return np.asarray(data, dtype=np.float32)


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
        if sc is None and sd is None:
            message = "音声取得用ライブラリが見つからないため音声取得を開始できません。"
            self.error_occurred.emit(message)
            self.finished.emit()
            return

        self._running = True
        self._stop_event.clear()
        try:
            capture_mode = (self._settings.capture_source_mode or "loopback").strip().lower()
            source_name, recorder, backend = _open_capture_recorder(
                capture_mode=capture_mode,
                device_id=self._settings.capture_device_id,
                channels=self._settings.channels,
            )
            if recorder is None:
                raise RuntimeError("音声取得元を開けませんでした。")

            target_rate = int(self._settings.sample_rate)
            block_frames = max(256, int(target_rate * 0.1))
            target_chunk_frames = max(block_frames, int(target_rate * self._settings.chunk_seconds))
            self.source_ready.emit(source_name)
            self.status_changed.emit(f"音声取得開始: {source_name}")
            self._logger.info("Audio capture started on source: %s backend=%s", source_name, backend)

            capture_channels = _capture_channels_for_runtime(self._settings.channels, backend=backend)
            with recorder(samplerate=target_rate, channels=capture_channels) as stream:
                chunk_index = 0
                buffer = np.empty(0, dtype=np.float32)
                while self._running and not self._stop_event.is_set():
                    data = stream.record(numframes=block_frames)
                    if self._stop_event.is_set():
                        break
                    mono = _to_mono(data)
                    if mono.size == 0:
                        continue
                    block_rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
                    block_peak = float(np.max(np.abs(mono))) if mono.size else 0.0
                    self.level_ready.emit(max(block_rms, block_peak))
                    buffer = np.concatenate((buffer, mono))
                    while buffer.size >= target_chunk_frames and self._running and not self._stop_event.is_set():
                        chunk_samples = buffer[:target_chunk_frames].copy()
                        buffer = buffer[target_chunk_frames:]
                        start_time = chunk_index * self._settings.chunk_seconds
                        end_time = start_time + (chunk_samples.size / target_rate)
                        rms_level = float(np.sqrt(np.mean(np.square(chunk_samples)))) if chunk_samples.size else 0.0
                        chunk = AudioChunk(
                            samples=chunk_samples,
                            sample_rate=target_rate,
                            start_time=start_time,
                            end_time=end_time,
                            rms_level=rms_level,
                        )
                        self.chunk_ready.emit(chunk)
                        chunk_index += 1
                if self._stop_event.is_set():
                    buffer = np.empty(0, dtype=np.float32)
        except Exception as exc:  # pragma: no cover - hardware dependent
            self._logger.exception("Audio capture failed.")
            self.error_occurred.emit(str(exc))
        finally:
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
    if sc is None and sd is None:
        raise RuntimeError("音声取得用ライブラリが見つからないため入力テストを実行できません。")

    source_name, recorder, backend = _open_capture_recorder(
        capture_mode=(capture_mode or "loopback").strip().lower(),
        device_id=device_id,
        channels=channels,
    )
    if recorder is None:
        raise RuntimeError("音声取得元を開けませんでした。")

    test_rate = max(8000, int(sample_rate))
    test_frames = max(1, int(test_rate * max(0.2, min(2.0, float(duration_seconds)))))
    test_channels = _capture_channels_for_runtime(channels, backend=backend)
    with recorder(samplerate=test_rate, channels=test_channels) as stream:
        data = stream.record(numframes=test_frames)
    mono = _to_mono(data)
    if mono.size == 0:
        return source_name, 0.0, 0.0
    rms_level = float(np.sqrt(np.mean(np.square(mono))))
    peak_level = float(np.max(np.abs(mono)))
    return source_name, rms_level, peak_level


def play_test_tone(selected_device_id: str, sample_rate: int = 44100, duration_seconds: float = 0.8) -> str:
    if sc is None:
        raise RuntimeError("soundcard がインストールされていないためテスト再生を開始できません。")
    speaker = _resolve_speaker(selected_device_id)
    if speaker is None:
        raise RuntimeError("テスト再生先の再生デバイスが見つかりません。")

    tone = _build_test_tone(sample_rate=sample_rate, duration_seconds=duration_seconds)
    speaker.play(tone, samplerate=sample_rate, channels=1)
    return str(getattr(speaker, "name", ""))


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
    if sc is None and sd is None:
        raise RuntimeError("音声取得用ライブラリが見つからないため録音テストを開始できません。")

    source_name, recorder, backend = _open_capture_recorder(
        capture_mode=(capture_mode or "loopback").strip().lower(),
        device_id=device_id,
        channels=channels,
    )
    if recorder is None:
        raise RuntimeError("音声取得元を開けませんでした。")

    duration_seconds = max(1.0, min(10.0, float(duration_seconds)))
    sample_rate = max(8000, int(sample_rate))
    block_frames = max(256, int(sample_rate * 0.1))
    total_frames = max(1, int(sample_rate * duration_seconds))
    if status_callback is not None:
        status_callback(f"録音中... {source_name} / {duration_seconds:.1f}秒")
    collected: list[np.ndarray] = []
    captured_frames = 0
    capture_channels = _capture_channels_for_runtime(channels, backend=backend)
    with recorder(samplerate=sample_rate, channels=capture_channels) as stream:
        while captured_frames < total_frames:
            frames = min(block_frames, total_frames - captured_frames)
            data = stream.record(numframes=frames)
            mono = _to_mono(data)
            if mono.size == 0:
                continue
            collected.append(mono)
            captured_frames += mono.size
            if level_callback is not None:
                rms = float(np.sqrt(np.mean(np.square(mono))))
                level_callback(max(0.0, min(1.0, rms)))
    mono = np.concatenate(collected) if collected else np.empty(0, dtype=np.float32)
    if mono.size == 0:
        raise RuntimeError("録音データが取得できませんでした。")
    rms_level = float(np.sqrt(np.mean(np.square(mono))))
    peak_level = float(np.max(np.abs(mono)))
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    _write_wav_file(wav_path, mono, sample_rate)
    if status_callback is not None:
        if rms_level < 1.0e-4:
            status_callback("録音完了: 入力がほぼ無音です。デバイス設定を確認してください。")
        else:
            status_callback("録音完了")
    return AudioTestRecordingResult(
        source_name=source_name,
        wav_path=wav_path,
        sample_rate=sample_rate,
        channels=1,
        duration_seconds=mono.size / sample_rate,
        rms_level=rms_level,
        peak_level=peak_level,
    )


def play_audio_file(
    wav_path: Path,
    selected_device_id: str,
    *,
    status_callback=None,
) -> AudioTestPlaybackResult:
    if sc is None:
        raise RuntimeError("soundcard がインストールされていないため再生テストを開始できません。")
    if not wav_path.exists():
        raise FileNotFoundError(f"録音WAVが見つかりません: {wav_path}")

    speaker = _resolve_speaker(selected_device_id)
    if speaker is None:
        raise RuntimeError("再生デバイスが見つかりません。")

    samples, sample_rate, channels = _read_wav_file(wav_path)
    if samples.size == 0:
        raise RuntimeError("録音WAVが空です。")
    if status_callback is not None:
        status_callback(f"再生中... {getattr(speaker, 'name', '再生デバイス')}")
    play_channels = 1 if samples.ndim == 1 else samples.shape[1]
    speaker.play(samples, samplerate=sample_rate, channels=play_channels)
    duration_seconds = float(samples.shape[0] / sample_rate) if sample_rate else 0.0
    return AudioTestPlaybackResult(
        device_name=str(getattr(speaker, "name", "再生デバイス")),
        wav_path=wav_path,
        sample_rate=sample_rate,
        channels=channels,
        duration_seconds=duration_seconds,
    )


def list_output_devices() -> list[AudioDeviceOption]:
    if sc is None:
        return []
    devices: list[AudioDeviceOption] = []
    seen: set[str] = set()
    try:
        speakers = sc.all_speakers()
    except Exception:
        return []
    for speaker in speakers:
        device_id = str(getattr(speaker, "id", ""))
        name = str(getattr(speaker, "name", "")).strip()
        if not device_id or device_id in seen:
            continue
        seen.add(device_id)
        devices.append(AudioDeviceOption(device_id=device_id, name=name or device_id))
    devices.sort(key=lambda item: item.name.lower())
    return devices


def list_capture_devices(capture_mode: str) -> list[AudioDeviceOption]:
    mode = (capture_mode or "loopback").strip().lower()
    if mode == "microphone":
        if sd is not None:
            return _list_sounddevice_microphones()
        if sc is None:
            return []
        return _list_microphones(include_loopback=False)
    if sc is None:
        return []
    return _list_speakers()


def default_capture_device_name(capture_mode: str) -> str:
    mode = (capture_mode or "loopback").strip().lower()
    try:
        if mode == "microphone":
            if sd is not None:
                device = _resolve_sounddevice_input_device("")
                return _sounddevice_input_device_name(device) or "既定のマイク"
            if sc is not None:
                microphone = sc.default_microphone()
                return str(getattr(microphone, "name", "")) or "既定のマイク"
            return "既定のマイク"
        if sc is not None:
            speaker = sc.default_speaker()
            return str(getattr(speaker, "name", "")) or "既定の再生デバイス"
    except Exception:
        pass
    return "既定の取得元"


def _resolve_speaker(selected_device_id: str) -> object | None:
    if sc is None:
        return None
    if selected_device_id:
        try:
            speakers = sc.all_speakers()
        except Exception:
            speakers = []
        for speaker in speakers:
            if str(getattr(speaker, "id", "")) == selected_device_id:
                return speaker
    try:
        return sc.default_speaker()
    except Exception:
        return None


def _sounddevice_input_device_name(device: int | str | None) -> str:
    if sd is None or device is None:
        return "マイク"
    try:
        info = sd.query_devices(device, kind="input")
    except Exception:
        return "マイク"
    return str(info.get("name", "")).strip() or "マイク"


def _sounddevice_input_recorder(device: int | str | None):
    def _factory(*, samplerate: int, channels: int):
        return _SoundDeviceRecorderSession(device, samplerate, channels)

    return _factory


def _resolve_sounddevice_input_device(selected_device_id: str) -> int | str | None:
    if sd is None:
        return None
    try:
        devices = sd.query_devices()
    except Exception:
        return None

    preferred: list[int] = []
    fallback: list[int] = []
    for index, device in enumerate(devices):
        try:
            if int(device.get("max_input_channels", 0)) <= 0:
                continue
        except Exception:
            continue
        if _is_wasapi_hostapi(int(device.get("hostapi", -1))):
            preferred.append(index)
        else:
            fallback.append(index)
    candidates = sorted(preferred or fallback, key=lambda idx: _sounddevice_input_device_score(devices[idx], idx))

    if selected_device_id:
        normalized = selected_device_id.strip()
        if normalized.startswith("sd:"):
            try:
                index = int(normalized.split(":", 1)[1])
            except Exception:
                index = -1
            if index in candidates:
                return index
        if normalized.isdigit():
            index = int(normalized)
            if index in candidates:
                return index
        for index in candidates:
            name = str(devices[index].get("name", "")).strip()
            if normalized == name or normalized.lower() in name.lower():
                return index

    try:
        default_device = getattr(sd.default, "device", None)
        if isinstance(default_device, (tuple, list)) and default_device:
            default_input = default_device[0]
            if default_input is not None:
                index = int(default_input)
                if index in candidates:
                    return index
    except Exception:
        pass

    return candidates[0] if candidates else None


def _resolve_microphone_soundcard(selected_device_id: str) -> object | None:
    if sc is None:
        return None
    if selected_device_id:
        try:
            microphones = sc.all_microphones(include_loopback=False)
        except Exception:
            microphones = []
        for microphone in microphones:
            if str(getattr(microphone, "id", "")) == selected_device_id:
                return microphone
    try:
        return sc.default_microphone()
    except Exception:
        return None


def _list_speakers() -> list[AudioDeviceOption]:
    devices: list[AudioDeviceOption] = []
    seen: set[str] = set()
    try:
        speakers = sc.all_speakers()
    except Exception:
        return []
    for speaker in speakers:
        device_id = str(getattr(speaker, "id", ""))
        name = str(getattr(speaker, "name", "")).strip()
        if not device_id or device_id in seen:
            continue
        seen.add(device_id)
        devices.append(AudioDeviceOption(device_id=device_id, name=name or device_id))
    devices.sort(key=lambda item: item.name.lower())
    return devices


def _list_sounddevice_microphones() -> list[AudioDeviceOption]:
    if sd is None:
        return []
    devices: list[AudioDeviceOption] = []
    seen: set[str] = set()
    try:
        all_devices = sd.query_devices()
    except Exception:
        return []
    preferred: list[tuple[int, AudioDeviceOption]] = []
    fallback: list[tuple[int, AudioDeviceOption]] = []
    for index, device in enumerate(all_devices):
        try:
            if int(device.get("max_input_channels", 0)) <= 0:
                continue
        except Exception:
            continue
        device_id = f"sd:{index}"
        name = str(device.get("name", "")).strip()
        hostapi = int(device.get("hostapi", -1))
        hostapi_name = _sounddevice_hostapi_name(hostapi)
        label = f"{name} [{hostapi_name}]" if hostapi_name else name
        if device_id in seen:
            continue
        seen.add(device_id)
        option = AudioDeviceOption(device_id=device_id, name=label or device_id)
        if _is_wasapi_hostapi(hostapi):
            preferred.append((_sounddevice_input_device_score(device, index), option))
        else:
            fallback.append((_sounddevice_input_device_score(device, index), option))
    preferred.sort(key=lambda item: (item[0], item[1].name.lower()))
    fallback.sort(key=lambda item: (item[0], item[1].name.lower()))
    return [item[1] for item in preferred + fallback]


def _list_microphones(include_loopback: bool) -> list[AudioDeviceOption]:
    devices: list[AudioDeviceOption] = []
    seen: set[str] = set()
    try:
        microphones = sc.all_microphones(include_loopback=include_loopback)
    except Exception:
        return []
    for microphone in microphones:
        device_id = str(getattr(microphone, "id", ""))
        name = str(getattr(microphone, "name", "")).strip()
        if not device_id or device_id in seen:
            continue
        seen.add(device_id)
        devices.append(AudioDeviceOption(device_id=device_id, name=name or device_id))
    devices.sort(key=lambda item: item.name.lower())
    return devices


def _open_capture_recorder(
    capture_mode: str,
    device_id: str,
    channels: int,
):
    if capture_mode == "microphone":
        if sd is not None:
            input_device = _resolve_sounddevice_input_device(device_id)
            if input_device is None:
                return "マイク", None, "sounddevice"
            return _sounddevice_input_device_name(input_device), _sounddevice_input_recorder(input_device), "sounddevice"
        microphone = _resolve_microphone_soundcard(device_id)
        if microphone is None:
            return "マイク", None, "soundcard"
        return str(getattr(microphone, "name", "マイク")), microphone.recorder, "soundcard"

    speaker = _resolve_speaker(device_id)
    if speaker is None:
        return "再生デバイス", None, "soundcard"
    microphone = sc.get_microphone(id=str(speaker.id), include_loopback=True)
    if microphone is None:
        return str(getattr(speaker, "name", "再生デバイス")), None, "soundcard"
    return str(getattr(speaker, "name", "再生デバイス")), microphone.recorder, "soundcard"


def _to_mono(data: np.ndarray) -> np.ndarray:
    array = np.asarray(data, dtype=np.float32)
    if array.ndim == 1:
        return array
    if array.ndim == 2:
        return np.mean(array, axis=1, dtype=np.float32)
    return np.empty(0, dtype=np.float32)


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


def _capture_channels_for_runtime(requested_channels: int, *, backend: str) -> int:
    channels = max(1, int(requested_channels))
    if backend == "soundcard" and sys.platform == "win32" and channels == 1:
        return 2
    return channels


def _is_wasapi_hostapi(hostapi_index: int) -> bool:
    if sd is None or hostapi_index < 0:
        return False
    try:
        hostapis = sd.query_hostapis()
    except Exception:
        return False
    if hostapi_index >= len(hostapis):
        return False
    name = str(hostapis[hostapi_index].get("name", "")).lower()
    return "wasapi" in name


def _sounddevice_hostapi_name(hostapi_index: int) -> str:
    if sd is None or hostapi_index < 0:
        return ""
    try:
        hostapis = sd.query_hostapis()
    except Exception:
        return ""
    if hostapi_index >= len(hostapis):
        return ""
    return str(hostapis[hostapi_index].get("name", "")).strip()


def _sounddevice_input_device_score(device: dict, index: int | None = None) -> int:
    name = str(device.get("name", "")).lower()
    score = 0
    if any(keyword in name for keyword in ("cable", "virtual", "mapper", "steam streaming", "oculus")):
        score += 100
    if "microphone" not in name and "マイク" not in name:
        score += 10
    hostapi = int(device.get("hostapi", -1))
    if not _is_wasapi_hostapi(hostapi):
        score += 20
    default_device = getattr(sd.default, "device", None) if sd is not None else None
    if index is not None and isinstance(default_device, (tuple, list)) and default_device:
        try:
            if int(default_device[0]) == int(index):
                score -= 5
        except Exception:
            pass
    return score


def _write_wav_file(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    pcm = np.clip(samples, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm.tobytes())


def _read_wav_file(path: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(path), "rb") as wav_file:
        channels = wav_file.getnchannels()
        sample_rate = wav_file.getframerate()
        frames = wav_file.getnframes()
        raw = wav_file.readframes(frames)
    if not raw:
        return np.empty(0, dtype=np.float32), sample_rate, channels
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32767.0
    if channels > 1:
        samples = samples.reshape(-1, channels)
    return samples.astype(np.float32, copy=False), sample_rate, channels
