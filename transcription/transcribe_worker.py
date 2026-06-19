from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot

from app.state import TranscriptionSettings
from audio.capture import AudioChunk
from logs.logger import get_logger
from transcription.postprocess import PostProcessor
from transcription.whisper_runner import TranscriptionResult, WhisperRunner


@dataclass
class TranscriptionTask:
    chunk: AudioChunk


class TranscriptionWorker(QObject):
    result_ready = Signal(object)
    status_changed = Signal(str)
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(self, settings: TranscriptionSettings, temp_dir: Path) -> None:
        super().__init__()
        self._logger = get_logger(__name__)
        self._settings = settings
        self._runner = WhisperRunner(settings, temp_dir)
        self._postprocess = PostProcessor(settings.aggressive_filter)
        self._queue: Queue[TranscriptionTask] = Queue(maxsize=8)
        self._running = False
        self._stop_event = Event()

    @Slot()
    def run(self) -> None:
        self._running = True
        self._stop_event.clear()
        self._postprocess.reset()
        self.status_changed.emit("文字起こし待機中")
        self._logger.info("Transcription worker started.")
        try:
            while self._running and not self._stop_event.is_set():
                try:
                    task = self._queue.get(timeout=0.2)
                except Empty:
                    continue
                if self._stop_event.is_set():
                    break
                try:
                    result = self._runner.transcribe(task.chunk)
                    normalized = self._postprocess.normalize(result.text)
                    if self._postprocess.should_emit(normalized):
                        emitted = TranscriptionResult(
                            text=normalized,
                            start_time=result.start_time,
                            end_time=result.end_time,
                            raw_output=result.raw_output,
                        )
                        self.result_ready.emit(emitted)
                        self.status_changed.emit(f"文字起こし: {normalized[:80]}")
                except Exception as exc:  # pragma: no cover - external process dependent
                    self._logger.exception("Transcription failed.")
                    self.error_occurred.emit(str(exc))
        finally:
            self._running = False
            self._drain_queue()
            self._runner.close()
            self.status_changed.emit("文字起こし停止")
            self._logger.info("Transcription worker stopped.")
            self.finished.emit()

    def enqueue_chunk(self, chunk: AudioChunk) -> None:
        if not self._running or self._stop_event.is_set() or not self._settings.enabled:
            return
        try:
            self._queue.put_nowait(TranscriptionTask(chunk=chunk))
        except Exception:
            self._logger.warning("Transcription queue full; dropping chunk starting at %.2fs", chunk.start_time)

    @Slot()
    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except Empty:
                break

