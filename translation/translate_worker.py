from __future__ import annotations

from queue import Empty, Queue
from threading import Event
from dataclasses import dataclass

import requests
from PySide6.QtCore import QObject, Signal, Slot

from app.state import TranslationSettings
from logs.logger import get_logger
from translation.ollama_client import OllamaClient, TranslationResult


@dataclass
class TranslationTask:
    source_text: str
    source_language: str
    target_language: str
    start_time: float | None
    end_time: float | None


class TranslationWorker(QObject):
    result_ready = Signal(object)
    status_changed = Signal(str)
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(self, settings: TranslationSettings) -> None:
        super().__init__()
        self._logger = get_logger(__name__)
        self._settings = settings
        self._client = OllamaClient(settings)
        self._queue: Queue[TranslationTask] = Queue(maxsize=1)
        self._running = False
        self._stop_event = Event()
        self._last_signature: tuple[str, str, str] | None = None
        self._last_output = ""

    @Slot()
    def run(self) -> None:
        self._running = True
        self._stop_event.clear()
        self.status_changed.emit("翻訳待機中")
        self._logger.info("Translation worker started. host=%s model=%s", self._settings.host, self._settings.model)
        try:
            while self._running and not self._stop_event.is_set():
                try:
                    task = self._queue.get(timeout=0.2)
                except Empty:
                    continue
                task = self._take_latest(task)
                if self._stop_event.is_set():
                    break
                if not self._settings.enabled:
                    continue
                signature = (task.source_text, task.source_language, task.target_language)
                if signature == self._last_signature and self._last_output:
                    cached = TranslationResult(
                        source_text=task.source_text,
                        translated_text=self._last_output,
                        source_language=task.source_language,
                        target_language=task.target_language,
                        start_time=task.start_time,
                        end_time=task.end_time,
                    )
                    self.result_ready.emit(cached)
                    continue
                try:
                    self._logger.info("Sending translation request to %s for: %s", self._settings.host, task.source_text[:80])
                    result = self._client.translate(task.source_text, task.source_language, task.target_language)
                    if self._stop_event.is_set():
                        break
                    self._last_signature = signature
                    self._last_output = result.translated_text
                    self.result_ready.emit(
                        TranslationResult(
                            source_text=result.source_text,
                            translated_text=result.translated_text,
                            source_language=result.source_language,
                            target_language=result.target_language,
                            start_time=task.start_time,
                            end_time=task.end_time,
                        )
                    )
                    self.status_changed.emit(f"翻訳結果: {result.translated_text[:80]}")
                except requests.exceptions.RequestException as exc:
                    if self._stop_event.is_set():
                        break
                    self._logger.warning("Translation backend unavailable at %s: %s", self._settings.host, exc)
                    self.error_occurred.emit(
                        "Ollama に接続できません。Ollama を起動してから翻訳を再開してください。"
                    )
                    self._running = False
                    self._stop_event.set()
                    break
                except Exception as exc:  # pragma: no cover - network/runtime dependent
                    if self._stop_event.is_set():
                        break
                    self._logger.exception("Translation failed.")
                    self.error_occurred.emit(str(exc))
        finally:
            self._running = False
            self._drain_queue()
            self._client.close()
            self.status_changed.emit("翻訳停止")
            self._logger.info("Translation worker stopped.")
            self.finished.emit()

    def enqueue_text(
        self,
        source_text: str,
        source_language: str,
        target_language: str,
        start_time: float | None,
        end_time: float | None,
    ) -> None:
        if not self._running or self._stop_event.is_set() or not self._settings.enabled:
            return
        source_text = source_text.strip()
        if not source_text:
            return
        self._drain_queue()
        try:
            self._logger.info(
                "Queued translation text for %s: %s",
                self._settings.host,
                source_text[:80],
            )
            self._queue.put_nowait(
                TranslationTask(
                    source_text=source_text,
                    source_language=source_language,
                    target_language=target_language,
                    start_time=start_time,
                    end_time=end_time,
                )
            )
        except Exception:
            self._logger.warning("Translation latest queue update failed: %s", source_text[:60])

    @Slot()
    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        self._client.close()

    def _take_latest(self, current_task: TranslationTask) -> TranslationTask:
        latest = current_task
        while True:
            try:
                latest = self._queue.get_nowait()
            except Empty:
                return latest

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except Empty:
                break
