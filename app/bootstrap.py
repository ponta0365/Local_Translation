from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from logs.logger import configure_logging, get_logger
from settings.settings_manager import SettingsManager
from setup.dependency_manager import SetupManager
from setup.setup_window import SetupDialog


def _resolve_runtime_root() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        runtime_root = Path(sys.executable).resolve().parent
        resource_root = Path(getattr(sys, "_MEIPASS", runtime_root)).resolve()
        return runtime_root, resource_root
    root = Path(__file__).resolve().parent.parent
    return root, root


def _initialize_ole() -> bool:
    if sys.platform != "win32":
        return False
    try:
        result = ctypes.windll.ole32.OleInitialize(None)
    except Exception:
        return False
    return result in (0, 1)


def _translation_only_missing_dependencies(missing_dependencies) -> bool:
    blocking_keys = {"whisper_executable", "whisper_model"}
    return not any(item.key in blocking_keys for item in missing_dependencies) and any(
        item.key.startswith("ollama_") for item in missing_dependencies
    )


def _whisper_dependencies_missing(missing_dependencies) -> bool:
    return any(item.key in {"whisper_executable", "whisper_model"} for item in missing_dependencies)


def _looks_like_english_only_whisper_model(model_name: str) -> bool:
    normalized = model_name.strip().lower()
    if not normalized:
        return False
    return normalized.endswith(".en") or normalized.endswith(".en-q5_1") or normalized.endswith(".en-q5_0")


def _find_multilingual_whisper_model_path(root_dir: Path) -> Path | None:
    candidates = [
        root_dir / "models" / "ggml-medium.bin",
        root_dir / "whisper.cpp" / "models" / "ggml-medium.bin",
        Path("D:/AI/whisper.cpp/models/ggml-medium.bin"),
        root_dir / "models" / "ggml-small.bin",
        root_dir / "whisper.cpp" / "models" / "ggml-small.bin",
        Path("D:/AI/whisper.cpp/models/ggml-small.bin"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _auto_apply_japanese_source_profile(settings, root_dir: Path, logger) -> bool:
    transcription = settings.transcription
    translation = settings.translation

    source_language = transcription.language.strip().lower()
    target_language = translation.target_language.strip().lower()
    model_name = transcription.model.strip()
    multilingual_model_path = _find_multilingual_whisper_model_path(root_dir)

    needs_profile = (
        source_language != "ja"
        or target_language != "en"
        or _looks_like_english_only_whisper_model(model_name)
    )
    if not needs_profile:
        return False

    if multilingual_model_path is None:
        logger.warning(
            "Japanese source profile was not applied automatically because a multilingual whisper model was not found."
        )
        return False

    transcription.language = "ja"
    translation.target_language = "en"
    transcription.model = multilingual_model_path.stem.removeprefix("ggml-")
    transcription.model_path = str(multilingual_model_path)
    return True


def _open_file_in_default_app(path: Path) -> bool:
    try:
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
    except Exception:
        return False
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def run() -> int:
    root_dir, resource_dir = _resolve_runtime_root()
    configure_logging(root_dir / "logs" / "app.log")
    logger = get_logger(__name__)

    ole_initialized = _initialize_ole()
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        from app.controller import AppController
        from app.state import SubtitleEntry

        app = QApplication(sys.argv)
        app.setApplicationName("Local Translation Overlay")

        settings_manager = SettingsManager(root_dir, resource_dir)
        settings = settings_manager.load()
        if _auto_apply_japanese_source_profile(settings, root_dir, logger):
            settings_manager.save(settings)
            logger.info("Japanese source profile applied automatically at startup.")
        try:
            setup_manager = SetupManager(root_dir, resource_dir)
        except Exception as exc:
            logger.exception("Dependency manifest could not be loaded.")
            prompt_path = root_dir / "config" / "dependency_manifest_ai_prompt.json"
            dialog = QMessageBox()
            dialog.setIcon(QMessageBox.Icon.Critical)
            dialog.setWindowTitle("依存定義の読み込みに失敗しました")
            dialog.setText("dependency_manifest.json またはその schema に問題があります。")
            dialog.setInformativeText(
                "手順: config/dependency_manifest_ai_prompt.json を AI に渡して新しい dependency_manifest.json を生成し、"
                "差し替えて再起動してください。"
            )
            open_prompt_button = dialog.addButton("AI指示ファイルを開く", QMessageBox.ButtonRole.ActionRole)
            dialog.addButton(QMessageBox.StandardButton.Close)
            dialog.setDetailedText(f"詳細: {exc}")
            dialog.exec()
            if dialog.clickedButton() == open_prompt_button:
                _open_file_in_default_app(prompt_path)
            return 1

        missing_dependencies = setup_manager.get_missing_dependencies(settings)
        if missing_dependencies and _translation_only_missing_dependencies(missing_dependencies):
            settings.translation.enabled = False
            logger.info("Ollama dependencies are missing; translation has been disabled for this run.")
            missing_dependencies = setup_manager.get_missing_dependencies(settings)

        runtime_translation_host = settings.translation.host
        ollama_process = None
        if settings.translation.enabled:
            runtime_translation_host, ollama_process = setup_manager.ensure_ollama_server(
                settings.translation.host,
                logger.info,
            )
            if runtime_translation_host is None:
                settings.translation.enabled = False
                logger.info(
                    "Ollama server is not reachable at %s; translation has been disabled for this run.",
                    settings.translation.host,
                )
            else:
                if runtime_translation_host != settings.translation.host:
                    settings.translation.host = runtime_translation_host
                    settings_manager.save(settings)
                    logger.info("Translation host updated to %s to avoid port conflict.", runtime_translation_host)
                logger.info("Translation host for this run: %s", runtime_translation_host)

        if missing_dependencies:
            auto_task = "japanese_voice_setup" if _whisper_dependencies_missing(missing_dependencies) else None
            if auto_task:
                logger.info("Japanese voice setup will auto-start in the setup dialog.")
            setup_dialog = SetupDialog(setup_manager, settings, auto_task=auto_task)
            if setup_dialog.exec() != SetupDialog.DialogCode.Accepted:
                logger.info("Setup canceled before application startup.")
                return 0
            settings_manager.save(settings)

        controller = AppController(
            settings_manager,
            setup_manager,
            settings,
            root_dir,
            translation_host_override=runtime_translation_host if runtime_translation_host != settings.translation.host else None,
            ollama_process=ollama_process,
        )
        app.aboutToQuit.connect(controller.shutdown)

        controller.start()
        controller.update_subtitle(
            SubtitleEntry(
                source_text="Phase 5 準備完了。開始して文字起こしと翻訳を確認してください。",
                translated_text="Phase 5 is ready. Start capture to verify transcription and translation.",
                source_language="ja",
                target_language="en",
            )
        )

        logger.info("Application started.")
        exit_code = app.exec()
        logger.info("Application exited with code %s.", exit_code)
        return exit_code
    finally:
        if ole_initialized and sys.platform == "win32":
            ctypes.windll.ole32.OleUninitialize()
