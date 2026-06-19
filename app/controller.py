from __future__ import annotations

from pathlib import Path
import subprocess
from dataclasses import replace

from PySide6.QtCore import QObject, QThread, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QClipboard

from app.state import AppSettings, SubtitleEntry
from audio.capture import (
    AudioCaptureWorker,
    AudioChunk,
    AudioTestPlaybackResult,
    AudioTestRecordingResult,
    AudioTestWorker,
    play_test_tone,
    probe_audio_input_level,
)
from logs.history_writer import SubtitleHistoryWriter
from logs.logger import get_logger
from overlay.overlay_window import OverlayWindow
from ui.diagnostics_dialog import DiagnosticsDialog
from setup.setup_window import SetupDialog
from transcription.transcribe_worker import TranscriptionWorker
from transcription.whisper_runner import TranscriptionResult
from translation.ollama_client import TranslationResult
from translation.translate_worker import TranslationWorker
from ui.settings_window import AdvancedSettingsDialog, SettingsWindow


class AppController(QObject):
    def __init__(
        self,
        settings_manager,
        setup_manager,
        settings: AppSettings,
        root_dir: Path,
        translation_host_override: str | None = None,
        ollama_process: subprocess.Popen | None = None,
    ) -> None:
        super().__init__()
        self._logger = get_logger(__name__)
        self._settings_manager = settings_manager
        self._setup_manager = setup_manager
        self._settings = settings
        self._root_dir = root_dir
        self._translation_host_override = translation_host_override
        self._ollama_process = ollama_process
        self._default_translation_host = settings.translation.host
        self._history_writer = SubtitleHistoryWriter(root_dir / "logs")
        self._audio_thread: QThread | None = None
        self._audio_worker: AudioCaptureWorker | None = None
        self._audio_test_thread: QThread | None = None
        self._audio_test_worker: AudioTestWorker | None = None
        self._transcription_thread: QThread | None = None
        self._transcription_worker: TranscriptionWorker | None = None
        self._translation_thread: QThread | None = None
        self._translation_worker: TranslationWorker | None = None
        self._is_running = False
        self._accept_translation_results = False
        self._translation_recovery_pending = False
        self._chunk_count = 0
        self._history_entries: list[SubtitleEntry] = []
        self._audio_test_dir = self._root_dir / "logs" / "audio_tests"
        self._audio_test_path = self._audio_test_dir / "audio_test_recording.wav"

        self.overlay_window = OverlayWindow()
        self.settings_window = SettingsWindow(root_dir)
        self._diagnostics_dialog: DiagnosticsDialog | None = None
        self._setup_dialog: SetupDialog | None = None
        self._advanced_settings_dialog: AdvancedSettingsDialog | None = None

        self.settings_window.settings_changed.connect(self.apply_settings)
        self.settings_window.test_requested.connect(self.show_test_subtitle)
        self.settings_window.test_audio_record_requested.connect(self.test_audio_record)
        self.settings_window.test_audio_playback_requested.connect(self.test_audio_playback)
        self.settings_window.test_audio_input_requested.connect(self.test_audio_input)
        self.settings_window.save_requested.connect(self.save_settings)
        self.settings_window.start_requested.connect(self.start_processing)
        self.settings_window.stop_requested.connect(self.stop_processing)
        self.settings_window.retry_translation_requested.connect(self.retry_translation)
        self.settings_window.open_setup_requested.connect(self.open_setup_dialog)
        self.settings_window.open_japanese_setup_requested.connect(self.open_japanese_setup_dialog)
        self.settings_window.open_advanced_settings_requested.connect(self.open_advanced_settings_dialog)
        self.settings_window.export_diagnostics_requested.connect(self.export_diagnostics)
        self.settings_window.copy_diagnostics_requested.connect(self.copy_diagnostics)
        self.settings_window.open_diagnostics_dialog_requested.connect(self.open_diagnostics_dialog)

    def start(self) -> None:
        self._cleanup_audio_test_files()
        self.settings_window.set_audio_test_file("")
        self.overlay_window.apply_settings(self._settings.overlay)
        self.settings_window.set_settings(self._settings)
        self.settings_window.set_translation_runtime_host(
            self._settings.translation.host if self._settings.translation.enabled else None
        )
        self.settings_window.set_history_entries(self._history_entries)
        self.settings_window.refresh_diagnostics()
        self.settings_window.set_runtime_status("待機中")
        self.settings_window.show_running_state(False)
        self._place_settings_window()
        self.overlay_window.show()
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()

    def update_subtitle(self, entry: SubtitleEntry) -> None:
        self.overlay_window.update_subtitle(entry, self._settings.overlay)

    def apply_settings(self, settings: AppSettings) -> None:
        self._settings.overlay = settings.overlay
        self._settings.audio = settings.audio
        self._settings.transcription = settings.transcription
        self._settings.translation = settings.translation
        self._settings.logging = settings.logging
        self.overlay_window.apply_settings(self._settings.overlay)
        self.overlay_window.update_subtitle(self.overlay_window.current_entry, self._settings.overlay)
        self.settings_window.set_translation_runtime_host(
            self._settings.translation.host if self._settings.translation.enabled else None
        )
        self.settings_window.set_runtime_status(
            "実行中は停止後に設定が反映されます。" if self._is_running else "設定を更新しました。"
        )

    def show_test_subtitle(self) -> None:
        self._logger.info("Showing dummy subtitle.")
        self.update_subtitle(
            SubtitleEntry(
                source_text="UI を止めずに、段階ごとに実装を進められます。",
                translated_text="We can keep iterating phase by phase without blocking the UI.",
                source_language="ja",
                target_language="en",
            )
        )

    def test_audio_output(self) -> None:
        if self._is_running:
            self.settings_window.set_runtime_status("音声取得中はテスト再生できません。停止してから実行してください。")
            return
        device_id = self._settings.audio.output_device_id
        self.settings_window.set_runtime_status("テスト再生中...")
        try:
            device_name = play_test_tone(device_id, sample_rate=self._settings.audio.sample_rate)
            if device_name:
                self.settings_window.set_runtime_status(f"テスト再生しました: {device_name}")
            else:
                self.settings_window.set_runtime_status("テスト再生しました。")
            self._logger.info("Audio test tone played on device: %s", device_name or device_id or "default")
        except Exception as exc:
            self.settings_window.set_runtime_status(f"テスト再生に失敗しました: {exc}")
            self._logger.exception("Audio test playback failed.")

    def test_audio_record(self) -> None:
        if self._is_running:
            self.settings_window.set_runtime_status("音声取得中は録音テストできません。停止してから実行してください。")
            return
        if self._audio_test_worker is not None or self._audio_test_thread is not None:
            self.settings_window.set_runtime_status("音声テストがすでに実行中です。")
            return
        self._start_audio_test_worker("record")

    def test_audio_playback(self) -> None:
        if self._is_running:
            self.settings_window.set_runtime_status("音声取得中は再生テストできません。停止してから実行してください。")
            return
        if self._audio_test_worker is not None or self._audio_test_thread is not None:
            self.settings_window.set_runtime_status("音声テストがすでに実行中です。")
            return
        self._start_audio_test_worker("playback")

    def test_audio_input(self) -> None:
        if self._is_running:
            self.settings_window.set_runtime_status("音声取得中は入力テストできません。停止してから実行してください。")
            return
        audio = self._settings.audio
        self.settings_window.set_runtime_status("入力テスト中...")
        try:
            source_name, rms_level, peak_level = probe_audio_input_level(
                audio.capture_source_mode,
                audio.capture_device_id,
                sample_rate=audio.sample_rate,
                channels=audio.channels,
                duration_seconds=0.8,
            )
            self.settings_window.set_audio_source(source_name)
            self.settings_window.set_audio_level(max(rms_level, peak_level))
            self.settings_window.set_runtime_status(
                f"入力テスト: {source_name} / RMS {rms_level:.5f} / Peak {peak_level:.5f}"
            )
            self._logger.info(
                "Audio input test source=%s rms=%.5f peak=%.5f",
                source_name,
                rms_level,
                peak_level,
            )
        except Exception as exc:
            self.settings_window.set_runtime_status(f"入力テストに失敗しました: {exc}")
            self._logger.exception("Audio input test failed.")

    def save_settings(self) -> None:
        self._settings_manager.save(self._settings)
        self.settings_window.refresh_diagnostics()
        self.settings_window.set_runtime_status("設定を保存しました。")
        self._logger.info("Settings saved.")

    def export_diagnostics(self) -> None:
        try:
            output_path = self.settings_window.export_diagnostics_json()
            self.settings_window.set_runtime_status(f"診断を保存しました: {output_path}")
            self._logger.info("Diagnostics exported to %s", output_path)
        except Exception as exc:
            self.settings_window.set_runtime_status(f"診断の保存に失敗しました: {exc}")
            self._logger.exception("Diagnostics export failed.")

    def copy_diagnostics(self) -> None:
        try:
            text = self.settings_window.copy_diagnostics_text()
            clipboard = QGuiApplication.clipboard()
            clipboard.setText(text, QClipboard.Mode.Clipboard)
            self.settings_window.set_runtime_status("診断をクリップボードにコピーしました。")
            self._logger.info("Diagnostics copied to clipboard.")
        except Exception as exc:
            self.settings_window.set_runtime_status(f"診断のコピーに失敗しました: {exc}")
            self._logger.exception("Diagnostics copy failed.")

    def open_diagnostics_dialog(self) -> None:
        if self._diagnostics_dialog is None:
            self._diagnostics_dialog = DiagnosticsDialog(
                snapshot_provider=self.settings_window.build_diagnostics_snapshot,
                export_callback=self.export_diagnostics,
                copy_callback=self.copy_diagnostics,
                open_log_folder_callback=self.settings_window.open_log_folder,
                parent=self.settings_window,
            )
            self._diagnostics_dialog.finished.connect(self._clear_diagnostics_dialog)
        self._diagnostics_dialog.refresh()
        self._diagnostics_dialog.show()
        self._diagnostics_dialog.raise_()
        self._diagnostics_dialog.activateWindow()

    def open_setup_dialog(self) -> None:
        self._open_setup_dialog(auto_task=None)

    def open_japanese_setup_dialog(self) -> None:
        self._open_setup_dialog(auto_task="japanese_voice_setup")

    def open_advanced_settings_dialog(self) -> None:
        if self._advanced_settings_dialog is None:
            self._advanced_settings_dialog = AdvancedSettingsDialog(self.settings_window, parent=self.settings_window)
            self._advanced_settings_dialog.finished.connect(self._clear_advanced_settings_dialog)
        self.settings_window.refresh_diagnostics()
        self._advanced_settings_dialog.show()
        self._advanced_settings_dialog.raise_()
        self._advanced_settings_dialog.activateWindow()

    def _open_setup_dialog(self, auto_task: str | None) -> None:
        if self._setup_dialog is None:
            self._setup_dialog = SetupDialog(
                self._setup_manager,
                self._settings,
                parent=self.settings_window,
                auto_task=auto_task,
            )
            self._setup_dialog.finished.connect(self._clear_setup_dialog)
        elif auto_task:
            self._setup_dialog.start_auto_task(auto_task)
        self._setup_dialog.refresh_status()
        self._setup_dialog.show()
        self._setup_dialog.raise_()
        self._setup_dialog.activateWindow()

    def _clear_diagnostics_dialog(self) -> None:
        self._diagnostics_dialog = None

    def _clear_setup_dialog(self) -> None:
        self._setup_dialog = None

    def _clear_advanced_settings_dialog(self) -> None:
        self._advanced_settings_dialog = None

    def start_processing(self) -> None:
        if self._is_running:
            self.settings_window.set_runtime_status("音声取得はすでに実行中です。")
            return

        self._logger.info(
            "Start requested. transcription=%s translation=%s translation_host=%s",
            self._settings.transcription.enabled,
            self._settings.translation.enabled,
            self._resolve_translation_host(),
        )
        self._chunk_count = 0
        self._history_entries.clear()
        self.settings_window.set_history_entries([])
        self._history_writer.start_session(self._settings.logging)
        self._translation_recovery_pending = False
        self.settings_window.set_settings(self._settings)
        self._accept_translation_results = self._settings.translation.enabled
        if self._settings.translation.enabled:
            self._start_translation_worker()
        if self._settings.transcription.enabled:
            self._start_transcription_worker()
        self._start_audio_worker()
        self._is_running = True
        self.settings_window.show_running_state(True)
        self.settings_window.set_runtime_status("音声取得を開始しています...")
        self._logger.info("Processing started.")

    def stop_processing(self) -> None:
        if not self._is_running:
            self.settings_window.set_runtime_status("音声取得は停止中です。")
            return
        self._accept_translation_results = False
        self.settings_window.set_runtime_status("音声取得を停止しています...")
        self.settings_window.show_running_state(False)
        if self._audio_worker is not None:
            self._audio_worker.stop()
        if self._transcription_worker is not None:
            self._transcription_worker.stop()
        if self._translation_worker is not None:
            self._translation_worker.stop()
        self._logger.info("Processing stop requested.")

    def retry_translation(self) -> None:
        if not self._is_running:
            self.settings_window.set_runtime_status("音声取得を開始してから翻訳を再試行してください。")
            return
        if self._translation_worker is not None and self._settings.translation.enabled:
            self.settings_window.set_runtime_status("翻訳はすでに動作中です。")
            return
        self._logger.info("Manual translation retry requested.")
        self._translation_recovery_pending = True
        self._attempt_translation_recovery()

    def shutdown(self) -> None:
        self.stop_processing()
        self._cleanup_audio_test_files()
        if self._audio_thread is not None:
            self._audio_thread.quit()
            self._audio_thread.wait(2000)
        if self._audio_test_thread is not None:
            self._audio_test_thread.quit()
            self._audio_test_thread.wait(5000)
        if self._transcription_thread is not None:
            self._transcription_thread.quit()
            self._transcription_thread.wait(3000)
        if self._translation_thread is not None:
            self._translation_thread.quit()
            self._translation_thread.wait(3000)
        self._history_writer.close_session()
        self._stop_ollama_process()

    def _start_audio_worker(self) -> None:
        self._audio_thread = QThread(self)
        self._audio_worker = AudioCaptureWorker(self._settings.audio)
        self._audio_worker.moveToThread(self._audio_thread)

        self._audio_thread.started.connect(self._audio_worker.run)
        self._audio_worker.source_ready.connect(self.settings_window.set_audio_source)
        self._audio_worker.level_ready.connect(self.settings_window.set_audio_level)
        self._audio_worker.chunk_ready.connect(self._handle_audio_chunk)
        self._audio_worker.status_changed.connect(self.settings_window.set_runtime_status)
        self._audio_worker.error_occurred.connect(self._handle_audio_error)
        self._audio_worker.finished.connect(self._handle_audio_finished)
        self._audio_worker.finished.connect(self._audio_thread.quit)
        self._audio_worker.finished.connect(self._audio_worker.deleteLater)
        self._audio_thread.finished.connect(self._cleanup_audio_thread)
        self._audio_thread.finished.connect(self._audio_thread.deleteLater)
        self._audio_thread.start()

    def _start_transcription_worker(self) -> None:
        self._transcription_thread = QThread(self)
        self._transcription_worker = TranscriptionWorker(
            self._settings.transcription,
            self._root_dir / "logs" / "transcription_temp",
        )
        self._transcription_worker.moveToThread(self._transcription_thread)

        self._transcription_thread.started.connect(self._transcription_worker.run)
        self._transcription_worker.result_ready.connect(self._handle_transcription_result)
        self._transcription_worker.status_changed.connect(self._handle_transcription_status)
        self._transcription_worker.error_occurred.connect(self._handle_transcription_error)
        self._transcription_worker.finished.connect(self._handle_transcription_finished)
        self._transcription_worker.finished.connect(self._transcription_thread.quit)
        self._transcription_worker.finished.connect(self._transcription_worker.deleteLater)
        self._transcription_thread.finished.connect(self._cleanup_transcription_thread)
        self._transcription_thread.finished.connect(self._transcription_thread.deleteLater)
        self._transcription_thread.start()

    def _start_translation_worker(self) -> None:
        self._translation_thread = QThread(self)
        runtime_translation_settings = replace(
            self._settings.translation,
            host=self._resolve_translation_host(),
        )
        self._logger.info("Starting translation worker with host %s.", runtime_translation_settings.host)
        self._translation_worker = TranslationWorker(runtime_translation_settings)
        self._translation_worker.moveToThread(self._translation_thread)

        self._translation_thread.started.connect(self._translation_worker.run)
        self._translation_worker.result_ready.connect(self._handle_translation_result)
        self._translation_worker.status_changed.connect(self._handle_translation_status)
        self._translation_worker.error_occurred.connect(self._handle_translation_error)
        self._translation_worker.finished.connect(self._handle_translation_finished)
        self._translation_worker.finished.connect(self._translation_thread.quit)
        self._translation_worker.finished.connect(self._translation_worker.deleteLater)
        self._translation_thread.finished.connect(self._cleanup_translation_thread)
        self._translation_thread.finished.connect(self._translation_thread.deleteLater)
        self._translation_thread.start()

    def _start_audio_test_worker(self, kind: str) -> None:
        # 録音確認用のWAVは文字起こし用より高いサンプリングレートで残す。
        # 人間が内容を確認しやすくするためで、実運用のWhisper設定は変更しない。
        test_sample_rate = max(self._settings.audio.sample_rate, 48000) if kind == "record" else self._settings.audio.sample_rate
        self._audio_test_thread = QThread(self)
        self._audio_test_worker = AudioTestWorker(
            kind=kind,
            capture_mode=self._settings.audio.capture_source_mode,
            capture_device_id=self._settings.audio.capture_device_id,
            output_device_id=self._settings.audio.output_device_id,
            sample_rate=test_sample_rate,
            channels=self._settings.audio.channels,
            duration_seconds=5.0 if kind == "record" else 0.0,
            wav_path=self._audio_test_path,
        )
        self._audio_test_worker.moveToThread(self._audio_test_thread)

        self._audio_test_thread.started.connect(self._audio_test_worker.run)
        self._audio_test_worker.status_changed.connect(self.settings_window.set_runtime_status)
        self._audio_test_worker.level_ready.connect(self.settings_window.set_audio_level)
        self._audio_test_worker.finished.connect(self._handle_audio_test_finished)
        self._audio_test_worker.finished.connect(self._audio_test_thread.quit)
        self._audio_test_worker.finished.connect(self._audio_test_worker.deleteLater)
        self._audio_test_thread.finished.connect(self._cleanup_audio_test_thread)
        self._audio_test_thread.finished.connect(self._audio_test_thread.deleteLater)
        self._audio_test_thread.start()

    def _handle_audio_chunk(self, chunk: AudioChunk) -> None:
        self._chunk_count += 1
        self._logger.info(
            "Audio chunk %s captured: %.2fs - %.2fs, rms=%.4f, samples=%s",
            self._chunk_count,
            chunk.start_time,
            chunk.end_time,
            chunk.rms_level,
            chunk.samples.size,
        )
        if self._transcription_worker is not None:
            self._transcription_worker.enqueue_chunk(chunk)
        self.settings_window.set_audio_level(chunk.rms_level)
        self.settings_window.set_runtime_status(
            f"受信チャンク {self._chunk_count}: {chunk.start_time:.1f}s - {chunk.end_time:.1f}s / RMS {chunk.rms_level:.4f}"
        )

    def _handle_transcription_result(self, result: TranscriptionResult) -> None:
        self._logger.info(
            "Transcription result %.2fs - %.2fs: %s",
            result.start_time,
            result.end_time,
            result.text,
        )
        overlay_entry = SubtitleEntry(
            source_text=result.text,
            translated_text="",
            source_language=self._settings.transcription.language,
            target_language=self._settings.translation.target_language,
            start_time=result.start_time,
            end_time=result.end_time,
        )
        history_entry = SubtitleEntry(
            source_text=result.text,
            translated_text="",
            source_language=self._settings.transcription.language,
            target_language=self._settings.translation.target_language,
            start_time=result.start_time,
            end_time=result.end_time,
        )
        self.update_subtitle(overlay_entry)
        self._upsert_history_entry(history_entry)
        if self._translation_worker is not None and self._settings.translation.enabled and self._accept_translation_results:
            self._translation_worker.enqueue_text(
                result.text,
                self._settings.transcription.language,
                self._settings.translation.target_language,
                result.start_time,
                result.end_time,
            )
        else:
            self._history_writer.append_entry(history_entry)
        self.settings_window.set_runtime_status(f"文字起こし結果: {result.text[:80]}")

    def _handle_translation_result(self, result: TranslationResult) -> None:
        if not self._accept_translation_results:
            self._logger.info("Late translation ignored after stop: %s", result.source_text)
            return
        self._logger.info("Translation result: %s => %s", result.source_text, result.translated_text)
        self._translation_recovery_pending = False
        current = self.overlay_window.current_entry
        translated_entry = SubtitleEntry(
            source_text=result.source_text,
            translated_text=result.translated_text,
            source_language=result.source_language,
            target_language=result.target_language,
            start_time=result.start_time,
            end_time=result.end_time,
        )
        self._upsert_history_entry(translated_entry)
        self._history_writer.append_entry(translated_entry)
        if (
            current.source_text == result.source_text
            and current.start_time == result.start_time
            and current.end_time == result.end_time
        ):
            self.update_subtitle(
                SubtitleEntry(
                    source_text=current.source_text,
                    translated_text=result.translated_text,
                    source_language=result.source_language,
                    target_language=result.target_language,
                    start_time=result.start_time,
                    end_time=result.end_time,
                )
            )
        self.settings_window.set_runtime_status(f"翻訳結果: {result.translated_text[:80]}")

    def _upsert_history_entry(self, entry: SubtitleEntry) -> None:
        for index in range(len(self._history_entries) - 1, -1, -1):
            existing = self._history_entries[index]
            if existing.source_text != entry.source_text:
                continue
            if entry.start_time is not None and existing.start_time != entry.start_time:
                continue
            self._history_entries[index] = entry
            self._trim_history_entries()
            self.settings_window.set_history_entries(self._history_entries)
            return
        self._history_entries.append(entry)
        self._trim_history_entries()
        self.settings_window.set_history_entries(self._history_entries)

    def _trim_history_entries(self) -> None:
        if len(self._history_entries) > 30:
            self._history_entries = self._history_entries[-30:]

    def _handle_audio_error(self, message: str) -> None:
        self._logger.error("Audio capture error: %s", message)
        self.settings_window.set_audio_level(0.0)
        self.settings_window.set_audio_source(f"エラー: {message}")
        self.settings_window.set_runtime_status(f"音声エラー: {message}")

    def _handle_transcription_error(self, message: str) -> None:
        self._logger.error("Transcription error: %s", message)
        self.settings_window.set_runtime_status(f"文字起こしエラー: {message}")

    def _handle_translation_error(self, message: str) -> None:
        if not self._accept_translation_results:
            return
        self._logger.error("Translation error: %s", message)
        if "Ollama" in message and "接続" in message and not self._translation_recovery_pending:
            self._translation_recovery_pending = True
            self._logger.warning("Translation backend error detected; scheduling recovery.")
            self.settings_window.set_runtime_status("翻訳バックエンドが切断されました。再接続を試みます...")
        if not self._translation_recovery_pending:
            self.settings_window.set_runtime_status(f"翻訳エラー: {message}")

    def _handle_transcription_status(self, message: str) -> None:
        self._logger.info("Transcription status: %s", message)

    def _handle_translation_status(self, message: str) -> None:
        self._logger.info("Translation status: %s", message)

    def _handle_audio_finished(self) -> None:
        self._logger.info("Audio capture finished.")
        self.settings_window.set_audio_level(0.0)

    def _handle_transcription_finished(self) -> None:
        self._logger.info("Transcription finished.")

    def _handle_translation_finished(self) -> None:
        self._logger.info("Translation finished.")

    def _handle_audio_test_finished(self, success: bool, message: str, payload: object) -> None:
        if not success:
            self.settings_window.set_runtime_status(f"音声テストに失敗しました: {message}")
            self._logger.error("Audio test failed: %s", message)
            return

        if message == "recorded" and isinstance(payload, AudioTestRecordingResult):
            self.settings_window.set_audio_test_file(str(payload.wav_path))
            self.settings_window.set_runtime_status(
                f"録音しました: {payload.source_name} / {payload.wav_path.name} / RMS {payload.rms_level:.5f}"
            )
            self._logger.info(
                "Audio test recording completed: source=%s path=%s rms=%.5f peak=%.5f",
                payload.source_name,
                payload.wav_path,
                payload.rms_level,
                payload.peak_level,
            )
            self._open_audio_test_file(payload.wav_path)
            return

        if message == "played" and isinstance(payload, AudioTestPlaybackResult):
            self.settings_window.set_runtime_status(f"再生しました: {payload.device_name}")
            self._logger.info(
                "Audio test playback completed: device=%s path=%s",
                payload.device_name,
                payload.wav_path,
            )
            return

        self.settings_window.set_runtime_status("音声テストが完了しました。")

    def _open_audio_test_file(self, wav_path: Path) -> None:
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(wav_path)))
        except Exception as exc:
            self._logger.warning("Failed to open audio test file: %s", exc)

    def _cleanup_audio_thread(self) -> None:
        self._audio_thread = None
        self._audio_worker = None
        self._sync_running_state()

    def _cleanup_audio_test_thread(self) -> None:
        self._audio_test_thread = None
        self._audio_test_worker = None
        self.settings_window.set_audio_test_file(str(self._audio_test_path) if self._audio_test_path.exists() else "")

    def _cleanup_audio_test_files(self) -> None:
        if not self._audio_test_dir.exists():
            return
        try:
            for path in self._audio_test_dir.glob("*.wav"):
                path.unlink(missing_ok=True)
            self.settings_window.set_audio_test_file("")
        except Exception:
            self._logger.exception("Audio test file cleanup failed.")

    def _cleanup_transcription_thread(self) -> None:
        self._transcription_thread = None
        self._transcription_worker = None
        self._sync_running_state()

    def _cleanup_translation_thread(self) -> None:
        self._translation_thread = None
        self._translation_worker = None
        self._sync_running_state()
        if self._translation_recovery_pending and self._is_running and self._settings.translation.enabled:
            QTimer.singleShot(0, self._attempt_translation_recovery)

    def _resolve_translation_host(self) -> str:
        current_host = self._settings.translation.host.strip()
        if self._translation_host_override and current_host == self._default_translation_host.strip():
            return self._translation_host_override
        return current_host

    def _attempt_translation_recovery(self) -> None:
        if not self._is_running or self._translation_worker is not None or not self._translation_recovery_pending:
            return
        self._logger.info("Attempting translation recovery on host %s.", self._resolve_translation_host())
        runtime_host, process = self._setup_manager.ensure_ollama_server(
            self._resolve_translation_host(),
            self.settings_window.set_runtime_status,
        )
        if runtime_host is None:
            self._translation_recovery_pending = False
            self.settings_window.set_runtime_status("翻訳バックエンドの復旧に失敗しました。")
            return
        if process is not None:
            self._ollama_process = process
        if runtime_host != self._default_translation_host.strip():
            self._translation_host_override = runtime_host
            self._settings.translation.host = runtime_host
            self._settings_manager.save(self._settings)
        self.settings_window.set_translation_runtime_host(runtime_host)
        self._translation_recovery_pending = False
        self._settings.translation.enabled = True
        self._start_translation_worker()
        self.settings_window.set_runtime_status(f"翻訳バックエンドを復旧しました: {runtime_host}")

    def _stop_ollama_process(self) -> None:
        process = self._ollama_process
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def _sync_running_state(self) -> None:
        audio_alive = self._audio_worker is not None
        trans_alive = self._transcription_worker is not None
        translation_alive = self._translation_worker is not None
        self._is_running = audio_alive or trans_alive or translation_alive
        self.settings_window.show_running_state(self._is_running)
        if not self._is_running:
            self.settings_window.set_translation_runtime_host(
                self._settings.translation.host if self._settings.translation.enabled else None
            )
        if not self._is_running:
            self._accept_translation_results = False
            self._history_writer.close_session()
            self.settings_window.set_runtime_status("音声取得停止")

    def _place_settings_window(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.settings_window.move(80, 80)
            return
        available = screen.availableGeometry()
        width = min(self.settings_window.width(), max(420, available.width() - 40))
        height = min(self.settings_window.height(), max(500, available.height() - 40))
        self.settings_window.resize(width, height)
        x = max(available.left() + 20, min(available.left() + 80, available.right() - width))
        y = max(available.top() + 20, min(available.top() + 80, available.bottom() - height))
        self.settings_window.move(x, y)

