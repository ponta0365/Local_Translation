from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import re
import subprocess
import wave
import socket
import time
from io import BytesIO

import numpy as np
import requests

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
        self._logger = None
        self._server_process: subprocess.Popen[bytes] | None = None
        self._server_port: int | None = None
        self._server_url: str | None = None
        from logs.logger import get_logger

        self._logger = get_logger(__name__)

    def transcribe(self, chunk: AudioChunk) -> TranscriptionResult:
        executable = Path(self._settings.executable_path).expanduser()
        model_path = Path(self._settings.model_path).expanduser()
        if not executable.is_file():
            raise FileNotFoundError(f"whisper.cpp 実行ファイルが見つかりません: {executable}")
        if not model_path.is_file():
            raise FileNotFoundError(f"whisper.cpp モデルが見つかりません: {model_path}")

        wav_path = self._temp_dir / f"chunk_{int(chunk.start_time * 1000):08d}.wav"
        wav_bytes = self._build_wav_bytes(chunk.samples, chunk.sample_rate)
        self._write_wav(wav_path, wav_bytes)
        return self._transcribe_via_server(executable, model_path, wav_path, wav_bytes, chunk)

    def close(self) -> None:
        process = self._server_process
        self._server_process = None
        self._server_url = None
        self._server_port = None
        if process is None:
            return
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def _transcribe_via_server(
        self,
        executable: Path,
        model_path: Path,
        wav_path: Path,
        wav_bytes: bytes,
        chunk: AudioChunk,
    ) -> TranscriptionResult:
        server_executable = self._find_server_executable(executable)
        if server_executable is None:
            return self._transcribe_via_cli(executable, model_path, wav_path, chunk)

        server_url = self._ensure_server(server_executable, model_path)
        if server_url is None:
            return self._transcribe_via_cli(executable, model_path, wav_path, chunk)

        try:
            response = requests.post(
                f"{server_url}/inference",
                files={"file": (wav_path.name, wav_bytes, "audio/wav")},
                data={"response_format": "json"},
                timeout=120,
            )
            output = response.text or ""
            if response.status_code != 200:
                raise RuntimeError(f"whisper-server 実行失敗: {response.status_code}\n{output.strip()}")
            text = self._extract_server_text(output)
            return TranscriptionResult(
                text=text,
                start_time=chunk.start_time,
                end_time=chunk.end_time,
                raw_output=output,
            )
        except Exception:
            self.close()
            return self._transcribe_via_cli(executable, model_path, wav_path, chunk)

    def _transcribe_via_cli(
        self,
        executable: Path,
        model_path: Path,
        wav_path: Path,
        chunk: AudioChunk,
    ) -> TranscriptionResult:
        output_base = self._temp_dir / f"chunk_{int(chunk.start_time * 1000):08d}"
        output_txt = output_base.with_suffix(".txt")
        command = [
            str(executable),
            "-m",
            str(model_path),
            "-f",
            str(wav_path),
            "-otxt",
            "-of",
            str(output_base),
            "-np",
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

        text = self._read_output_text(output_txt)
        if not text:
            text = self._extract_text(output)
        try:
            output_txt.unlink(missing_ok=True)
        except Exception:
            pass
        return TranscriptionResult(
            text=text,
            start_time=chunk.start_time,
            end_time=chunk.end_time,
            raw_output=output,
        )

    @staticmethod
    def _build_wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
        pcm = np.clip(samples, -1.0, 1.0)
        pcm = (pcm * 32767.0).astype(np.int16)
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(pcm.tobytes())
        return buffer.getvalue()

    @staticmethod
    def _write_wav(path: Path, wav_bytes: bytes) -> None:
        path.write_bytes(wav_bytes)

    def _find_server_executable(self, executable: Path) -> Path | None:
        candidates = [
            executable.with_name("whisper-server.exe"),
            executable.with_name("whisper-server"),
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _ensure_server(self, server_executable: Path, model_path: Path) -> str | None:
        if self._server_process is not None and self._server_url is not None:
            if self._server_process.poll() is None:
                return self._server_url
            self.close()

        port = self._find_free_port()
        if port is None:
            return None

        command = [
            str(server_executable),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "-m",
            str(model_path),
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
        try:
            self._server_process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
        except Exception:
            self._server_process = None
            return None

        server_url = f"http://127.0.0.1:{port}"
        if self._logger is not None:
            self._logger.info("whisper-server starting on %s using %s", server_url, server_executable)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if self._server_process.poll() is not None:
                self.close()
                return None
            if self._port_open(port):
                self._server_port = port
                self._server_url = server_url
                if self._logger is not None:
                    self._logger.info("whisper-server ready: %s", server_url)
                return server_url
            time.sleep(0.1)
        self.close()
        return None

    @staticmethod
    def _find_free_port() -> int | None:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                return int(sock.getsockname()[1])
        except OSError:
            return None

    @staticmethod
    def _port_open(port: int) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            return False

    @staticmethod
    def _extract_text(output: str) -> str:
        lines: list[str] = []
        for line in output.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            stripped = re.sub(r"^\[[^\]]+\]\s*", "", stripped)
            if stripped.startswith("read_audio_data:"):
                continue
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

    @staticmethod
    def _extract_server_text(output: str) -> str:
        try:
            payload = json.loads(output)
        except Exception:
            return WhisperRunner._extract_text(output)
        if isinstance(payload, dict):
            text = payload.get("text")
            if isinstance(text, str):
                return text.strip()
        return WhisperRunner._extract_text(output)

    @staticmethod
    def _read_output_text(path: Path) -> str:
        try:
            if not path.exists():
                return ""
            lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]
        except Exception:
            return ""
        texts = []
        for line in lines:
            if not line:
                continue
            if line.startswith("read_audio_data:"):
                continue
            texts.append(line)
        return " ".join(texts).strip()
