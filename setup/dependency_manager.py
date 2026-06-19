from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from zipfile import ZipFile
from socket import socket, AF_INET, SOCK_STREAM
from urllib.parse import urlparse

import requests
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

from app.state import AppSettings


@dataclass
class DependencyItem:
    key: str
    title: str
    ok: bool
    detail: str


class SetupManager:
    def __init__(self, root_dir: Path, resource_dir: Path | None = None) -> None:
        self.root_dir = root_dir
        self.resource_dir = resource_dir or root_dir
        self.config_dir = root_dir / "config"
        self.manifest_path = self.resource_dir / "config" / "dependency_manifest.json"
        self._manifest = self._load_manifest()

    def get_whisper_package_options(self) -> list[dict]:
        return list(self._manifest.get("whisper_packages", []))

    def get_whisper_model_options(self) -> list[dict]:
        return list(self._manifest.get("whisper_models", []))

    def get_ollama_model_options(self) -> list[dict]:
        return list(self._manifest.get("ollama_models", []))

    def has_nvidia_gpu(self) -> bool:
        for name in self._enumerate_video_controller_names():
            normalized = name.strip().lower()
            if "nvidia" in normalized or "rtx" in normalized:
                return True
        return False

    def preferred_whisper_package_id(self) -> str:
        return "windows-x64-cuda-12.4-test" if self.has_nvidia_gpu() else "windows-x64-cpu"

    @staticmethod
    def _whisper_search_roots() -> list[Path]:
        return [
            Path("D:/AI/whisper.cpp_20260620"),
            Path("D:/AI/whisper.cpp令和8年6月20日(土)更新版"),
            Path("D:/AI/whisper.cpp"),
        ]

    @classmethod
    def _whisper_model_dirs(cls) -> list[Path]:
        return [root / "models" for root in cls._whisper_search_roots()]

    @staticmethod
    def _parse_local_host(host: str) -> tuple[str, int] | None:
        parsed = urlparse(host if "://" in host else f"http://{host}")
        if parsed.hostname not in {"127.0.0.1", "localhost"}:
            return None
        if parsed.port is None:
            return None
        return parsed.hostname, parsed.port

    @staticmethod
    def _format_local_host(hostname: str, port: int) -> str:
        return f"http://{hostname}:{port}"

    @staticmethod
    def _find_free_port(hostname: str = "127.0.0.1") -> int | None:
        try:
            with socket(AF_INET, SOCK_STREAM) as sock:
                sock.bind((hostname, 0))
                return int(sock.getsockname()[1])
        except OSError:
            return None

    @staticmethod
    def _start_ollama_server(ollama_cmd: str, bind_host: str) -> subprocess.Popen[bytes] | None:
        startupinfo = None
        creationflags = 0
        if hasattr(subprocess, "STARTUPINFO") and hasattr(subprocess, "CREATE_NO_WINDOW"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        try:
            env = os.environ.copy()
            env["OLLAMA_HOST"] = bind_host
            return subprocess.Popen(
                [ollama_cmd, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=env,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
        except Exception:
            return None

    def find_existing_whisper_executables(self) -> list[Path]:
        candidates: list[Path] = []
        seen: set[str] = set()
        search_roots = [self.root_dir / "whisper.cpp", *self._whisper_search_roots()]
        current = os.environ.get("LOCALAPPDATA")
        if current:
            search_roots.append(Path(current) / "whisper.cpp")
        for root in search_roots:
            try:
                if not root.exists():
                    continue
                for path in sorted(root.rglob("whisper-cli.exe")):
                    resolved = str(path.resolve()).lower()
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    candidates.append(path.resolve())
            except OSError:
                continue
        return candidates

    @staticmethod
    def _enumerate_video_controller_names() -> list[str]:
        commands = [
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
            ],
            ["wmic", "path", "win32_VideoController", "get", "name"],
        ]
        for command in commands:
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=10,
                )
            except Exception:
                continue
            if completed.returncode != 0:
                continue
            names = []
            for line in completed.stdout.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.lower() == "name":
                    continue
                names.append(stripped)
            if names:
                return names
        return []

    def get_missing_dependencies(self, settings: AppSettings) -> list[DependencyItem]:
        results = self.get_dependency_status(settings)
        return [item for item in results if not item.ok]

    def get_dependency_status(self, settings: AppSettings) -> list[DependencyItem]:
        items: list[DependencyItem] = []
        if settings.transcription.enabled:
            exe_path = Path(settings.transcription.executable_path) if settings.transcription.executable_path else None
            model_path = Path(settings.transcription.model_path) if settings.transcription.model_path else None
            items.append(
                DependencyItem(
                    key="whisper_executable",
                    title="whisper.cpp 実行ファイル",
                    ok=bool(exe_path and exe_path.exists()),
                    detail=str(exe_path) if exe_path else "未設定",
                )
            )
            items.append(
                DependencyItem(
                    key="whisper_model",
                    title="Whisper モデル",
                    ok=bool(model_path and model_path.exists()),
                    detail=str(model_path) if model_path else "未設定",
                )
            )
        if settings.translation.enabled:
            ollama_cmd = self.find_ollama_command()
            items.append(
                DependencyItem(
                    key="ollama_executable",
                    title="Ollama 本体",
                    ok=ollama_cmd is not None,
                    detail=ollama_cmd or "未検出",
                )
            )
            model_name = settings.translation.model.strip()
            installed = bool(model_name and ollama_cmd and self.is_ollama_model_installed(model_name))
            items.append(
                DependencyItem(
                    key="ollama_model",
                    title="翻訳モデル",
                    ok=installed,
                    detail=model_name or "未設定",
                )
            )
        return items

    def apply_existing_whisper_executable(self, settings: AppSettings, executable_path: str) -> Path:
        path = Path(executable_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"whisper.cpp 実行ファイルが見つかりません: {path}")
        settings.transcription.executable_path = str(path)
        return path

    def apply_whisper_package(self, settings: AppSettings, package_id: str) -> dict | None:
        for item in self.get_whisper_package_options():
            if item.get("id") != package_id:
                continue
            settings.transcription.executable_path = str(
                self.root_dir / "whisper.cpp" / package_id / item["executable_name"]
            )
            return item
        return None

    def apply_whisper_model(self, settings: AppSettings, model_id: str) -> dict | None:
        for item in self.get_whisper_model_options():
            if item.get("id") != model_id:
                continue
            model_path = self.resolve_whisper_model_path(str(item["file_name"]))
            if model_path is None:
                model_path = self.root_dir / "models" / item["file_name"]
            settings.transcription.model = item["id"]
            settings.transcription.model_path = str(model_path)
            return item
        return None

    def resolve_whisper_model_path(self, file_name: str) -> Path | None:
        candidate_dirs = [*self._whisper_model_dirs(), self.root_dir / "models", self.root_dir / "whisper.cpp" / "models"]
        for base_dir in candidate_dirs:
            candidate = base_dir / file_name
            if candidate.exists():
                return candidate
        return None

    def apply_ollama_model(self, settings: AppSettings, model_name: str) -> None:
        settings.translation.model = model_name

    def download_whisper_package(self, package: dict, progress_cb: Callable[[str], None] | None = None) -> Path:
        packages_dir = self.root_dir / "whisper.cpp"
        packages_dir.mkdir(parents=True, exist_ok=True)
        target_dir = packages_dir / package["id"]
        target_dir.mkdir(parents=True, exist_ok=True)
        archive_path = target_dir / package["archive_name"]
        if progress_cb:
            progress_cb(f"whisper.cpp パッケージ取得開始: {package['label']}")
        self._download_to_path(package["url"], archive_path, progress_cb)
        extracted = self._extract_whisper_package(target_dir, archive_path, package["executable_name"])
        if progress_cb:
            progress_cb(f"whisper.cpp 展開完了: {extracted}")
        return extracted

    def download_whisper_model(self, model: dict, progress_cb: Callable[[str], None] | None = None) -> Path:
        models_dir = self.root_dir / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        destination = models_dir / model["file_name"]
        if destination.exists():
            if progress_cb:
                progress_cb(f"既に存在します: {destination}")
            return destination
        self._download_to_path(model["url"], destination, progress_cb, "Whisper モデル")
        if progress_cb:
            progress_cb(f"Whisper モデル取得完了: {destination.name}")
        return destination

    def pull_ollama_model(self, model_name: str, progress_cb: Callable[[str], None] | None = None) -> None:
        ollama_cmd = self.find_ollama_command()
        if ollama_cmd is None:
            raise RuntimeError("Ollama が見つかりません。先にインストールしてください。")
        startupinfo = None
        creationflags = 0
        if hasattr(subprocess, "STARTUPINFO") and hasattr(subprocess, "CREATE_NO_WINDOW"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            [ollama_cmd, "pull", model_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        assert process.stdout is not None
        for line in process.stdout:
            if progress_cb:
                progress_cb(line.strip())
        if process.wait() != 0:
            raise RuntimeError(f"ollama pull に失敗しました: {model_name}")

    def find_ollama_command(self) -> str | None:
        from_path = shutil.which("ollama")
        if from_path:
            return from_path
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidate = Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
            if candidate.exists():
                return str(candidate)
        return None

    def is_ollama_server_available(self, host: str) -> bool:
        base_url = host.rstrip("/")
        try:
            response = requests.get(f"{base_url}/api/version", timeout=2)
            return response.ok
        except requests.RequestException:
            return False

    def ensure_ollama_server(
        self,
        requested_host: str,
        progress_cb: Callable[[str], None] | None = None,
    ) -> tuple[str | None, subprocess.Popen[bytes] | None]:
        if progress_cb:
            progress_cb(f"Ollama 接続確認: {requested_host}")
        if self.is_ollama_server_available(requested_host):
            if progress_cb:
                progress_cb(f"Ollama は既に起動しています: {requested_host}")
            return requested_host, None

        ollama_cmd = self.find_ollama_command()
        if ollama_cmd is None:
            if progress_cb:
                progress_cb("Ollama コマンドが見つかりません。")
            return None, None

        local_host = self._parse_local_host(requested_host)
        if local_host is None:
            if progress_cb:
                progress_cb(f"起動対象がローカルホストではありません: {requested_host}")
            return None, None

        hostname, _port = local_host
        for _ in range(5):
            free_port = self._find_free_port(hostname)
            if free_port is None:
                if progress_cb:
                    progress_cb(f"{hostname} で空きポートを見つけられませんでした。")
                break
            runtime_host = self._format_local_host(hostname, free_port)
            if progress_cb:
                progress_cb(f"Ollama 起動試行: {runtime_host}")
            process = self._start_ollama_server(ollama_cmd, f"{hostname}:{free_port}")
            if process is None:
                if progress_cb:
                    progress_cb(f"Ollama プロセス起動に失敗しました: {runtime_host}")
                continue
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if self.is_ollama_server_available(runtime_host):
                    if progress_cb:
                        progress_cb(f"Ollama 起動完了: {runtime_host}")
                    return runtime_host, process
                if process.poll() is not None:
                    if progress_cb:
                        progress_cb(
                            f"Ollama 起動中に終了しました: {runtime_host} (code={process.returncode})"
                        )
                    break
                time.sleep(0.5)
            try:
                if progress_cb:
                    progress_cb(f"Ollama 起動待機がタイムアウトしました: {runtime_host}")
                process.terminate()
                process.wait(timeout=5)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        if progress_cb:
            progress_cb("Ollama を起動できませんでした。")
        return None, None

    def is_ollama_model_installed(self, model_name: str) -> bool:
        ollama_cmd = self.find_ollama_command()
        if ollama_cmd is None:
            return False
        startupinfo = None
        creationflags = 0
        if hasattr(subprocess, "STARTUPINFO") and hasattr(subprocess, "CREATE_NO_WINDOW"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        completed = subprocess.run(
            [ollama_cmd, "list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            startupinfo=startupinfo,
            creationflags=creationflags,
            timeout=20,
        )
        if completed.returncode != 0:
            return False
        return any(line.split() and line.split()[0] == model_name for line in completed.stdout.splitlines()[1:])

    def _download_to_path(
        self,
        url: str,
        destination: Path,
        progress_cb: Callable[[str], None] | None = None,
        label: str = "ダウンロード",
    ) -> Path:
        if destination.exists() and destination.stat().st_size > 0:
            if progress_cb:
                progress_cb(f"既に存在します: {destination}")
            return destination
        response = requests.get(url, stream=True, timeout=(10, 600), allow_redirects=True)
        response.raise_for_status()
        total = int(response.headers.get("content-length") or 0)
        downloaded = 0
        with destination.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total > 0:
                    percent = downloaded * 100 // total
                    progress_cb(f"{label} 中... {percent}%")
        return destination

    @staticmethod
    def _extract_whisper_package(target_dir: Path, archive_path: Path, executable_name: str) -> Path:
        extract_root = target_dir / "payload"
        if extract_root.exists():
            shutil.rmtree(extract_root)
        extract_root.mkdir(parents=True, exist_ok=True)
        with ZipFile(archive_path, "r") as archive:
            archive.extractall(extract_root)
        candidates = sorted(extract_root.rglob(executable_name))
        if not candidates:
            raise RuntimeError(f"{executable_name} が ZIP 内に見つかりません。")
        source_exe = candidates[0]
        final_exe = target_dir / executable_name
        shutil.copy2(source_exe, final_exe)
        for sibling in source_exe.parent.iterdir():
            if sibling.is_file() and sibling.name.lower() != executable_name.lower():
                shutil.copy2(sibling, target_dir / sibling.name)
        return final_exe

    def _load_manifest(self) -> dict:
        if not self.manifest_path.exists():
            return {"whisper_packages": [], "whisper_models": [], "ollama_models": []}
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        schema_path = self.resource_dir / "config" / "dependency_manifest.schema.json"
        if schema_path.exists():
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            validator = Draft202012Validator(schema, format_checker=FormatChecker())
            errors = sorted(validator.iter_errors(manifest), key=lambda error: list(error.path))
            if errors:
                message = "; ".join(_format_schema_error(error) for error in errors[:5])
                raise ValueError(f"dependency_manifest.json の検証に失敗しました: {message}")
        return manifest


def _format_schema_error(error: ValidationError) -> str:
    path = ".".join(str(part) for part in error.absolute_path) or "<root>"
    return f"{path}: {error.message}"
