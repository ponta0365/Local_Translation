from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import wave

import numpy as np

from app.state import TranscriptionSettings
from audio.capture import AudioChunk


@dataclass
class TranscriptionResult:
    text: str
    start_time: float
    end_time: float
    raw_output: str = ""


class WhisperRunner:
    def __init__(self, settings: TranscriptionSettings, temp_dir: Path) -> None:
        self._settings = settings
        self._temp_dir = temp_dir
        self._temp_dir.mkdir(parents=True, exist_ok=True)

    def transcribe(self, chunk: AudioChunk) -> TranscriptionResult:
        executable = Path(self._settings.executable_path).expanduser()
        model_path = Path(self._settings.model_path).expanduser()
        if not executable.is_file():
            raise FileNotFoundError(f"whisper.cpp 実行ファイルが見つかりません: {executable}")
        if not model_path.is_file():
            raise FileNotFoundError(f"whisper.cpp モデルが見つかりません: {model_path}")

        wav_path = self._temp_dir / f"chunk_{int(chunk.start_time * 1000):08d}.wav"
        self._write_wav(wav_path, chunk.samples, chunk.sample_rate)

        command = [
            str(executable),
            "-m",
            str(model_path),
            "-f",
            str(wav_path),
            "-l",
            self._settings.language,
            "-nt",
            "-bs",
            str(self._settings.beam_size),
        ]
        startupinfo = None
        creationflags = 0
        if hasattr(subprocess, "STARTUPINFO") and hasattr(subprocess, "CREATE_NO_WINDOW"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        output = (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")
        if completed.returncode != 0:
            raise RuntimeError(f"whisper.cpp 実行失敗: {completed.returncode}\n{output.strip()}")

        text = self._extract_text(output)
        return TranscriptionResult(
            text=text,
            start_time=chunk.start_time,
            end_time=chunk.end_time,
            raw_output=output,
        )

    @staticmethod
    def _write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
        pcm = np.clip(samples, -1.0, 1.0)
        pcm = (pcm * 32767.0).astype(np.int16)
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(pcm.tobytes())

    @staticmethod
    def _extract_text(output: str) -> str:
        lines: list[str] = []
        for line in output.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            stripped = re.sub(r"^\[[^\]]+\]\s*", "", stripped)
            if stripped.startswith("main:") or stripped.startswith("whisper_") or stripped.startswith("system_info"):
                continue
            if stripped.startswith("output_txt") or stripped.startswith("output_vtt") or stripped.startswith("output_srt"):
                continue
            if stripped.startswith("ggml_") or stripped.startswith("vulkan"):
                continue
            stripped = re.split(r"\bggml_[A-Za-z0-9_:. -]*", stripped, maxsplit=1)[0]
            stripped = re.split(r"\bsystem_info\b", stripped, maxsplit=1)[0]
            stripped = re.split(r"\bmain:\b", stripped, maxsplit=1)[0]
            stripped = stripped.strip(" |")
            if stripped:
                lines.append(stripped)
        return " ".join(lines).strip()
