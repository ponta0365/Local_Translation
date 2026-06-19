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
    english_text: str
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
        self._last_input = ""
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
                if task.english_text == self._last_input and self._last_output:
                    cached = TranslationResult(
                        english_text=task.english_text,
                        japanese_text=self._last_output,
                        start_time=task.start_time,
                        end_time=task.end_time,
                    )
                    self.result_ready.emit(cached)
                    continue
                try:
                    self._logger.info("Sending translation request to %s for: %s", self._settings.host, task.english_text[:80])
                    result = self._client.translate(task.english_text)
                    if self._stop_event.is_set():
                        break
                    self._last_input = task.english_text
                    self._last_output = result.japanese_text
                    self.result_ready.emit(
                        TranslationResult(
                            english_text=result.english_text,
                            japanese_text=result.japanese_text,
                            start_time=task.start_time,
                            end_time=task.end_time,
                        )
                    )
                    self.status_changed.emit(f"翻訳結果: {result.japanese_text[:80]}")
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

    def enqueue_text(self, english_text: str, start_time: float | None, end_time: float | None) -> None:
        if not self._running or self._stop_event.is_set() or not self._settings.enabled:
            return
        english_text = english_text.strip()
        if not english_text:
            return
        self._drain_queue()
        try:
            self._logger.info(
                "Queued translation text for %s: %s",
                self._settings.host,
                english_text[:80],
            )
            self._queue.put_nowait(TranslationTask(english_text=english_text, start_time=start_time, end_time=end_time))
        except Exception:
            self._logger.warning("Translation latest queue update failed: %s", english_text[:60])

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
