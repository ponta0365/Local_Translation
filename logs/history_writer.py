from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from app.state import LoggingSettings, SubtitleEntry


class SubtitleHistoryWriter:
    def __init__(self, logs_dir: Path) -> None:
        self._logs_dir = logs_dir
        self._history_file = None
        self._history_path: Path | None = None
        self._save_history = False
        self._save_srt = False
        self._temp_history_only = False
        self._last_signature: tuple[str, str, str, str, float | None, float | None] | None = None

    def start_session(self, settings: LoggingSettings) -> None:
        self.close_session()
        self._save_history = settings.enabled and settings.save_history
        self._save_srt = settings.enabled and settings.save_srt
        self._temp_history_only = False
        self._last_signature = None
        self._history_path = None

        if not self._save_history and not self._save_srt:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._logs_dir.mkdir(parents=True, exist_ok=True)

        history_dir = self._logs_dir / "history"
        history_dir.mkdir(parents=True, exist_ok=True)
        if self._save_history:
            self._history_path = history_dir / f"subtitle_history_{timestamp}.jsonl"
        else:
            self._history_path = history_dir / f"_session_{timestamp}.jsonl"
            self._temp_history_only = True
        self._history_file = self._history_path.open("a", encoding="utf-8")

    def append_entry(self, entry: SubtitleEntry) -> None:
        if self._history_file is None:
            return
        if not entry.source_text and not entry.translated_text:
            return

        signature = (
            entry.source_text,
            entry.translated_text,
            entry.source_language,
            entry.target_language,
            entry.start_time,
            entry.end_time,
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature

        payload = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "start_time": entry.start_time,
            "end_time": entry.end_time,
            "source_text": entry.source_text,
            "translated_text": entry.translated_text,
            "source_language": entry.source_language,
            "target_language": entry.target_language,
        }
        self._history_file.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._history_file.flush()

    def close_session(self) -> None:
        history_path = self._history_path
        save_srt = self._save_srt
        temp_history_only = self._temp_history_only

        if self._history_file is not None:
            self._history_file.close()
            self._history_file = None

        if save_srt and history_path is not None and history_path.exists():
            self._write_srt_from_history(history_path)

        if temp_history_only and history_path is not None and history_path.exists():
            history_path.unlink(missing_ok=True)

        self._history_path = None
        self._save_history = False
        self._save_srt = False
        self._temp_history_only = False
        self._last_signature = None

    def _write_srt_from_history(self, history_path: Path) -> None:
        lines = history_path.read_text(encoding="utf-8").splitlines()
        if not lines:
            return

        timestamp = history_path.stem.removeprefix("subtitle_history_").removeprefix("_session_")
        srt_dir = self._logs_dir / "srt"
        srt_dir.mkdir(parents=True, exist_ok=True)
        srt_path = srt_dir / f"subtitle_{timestamp}.srt"

        blocks: list[str] = []
        index = 0
        for line in lines:
            if not line.strip():
                continue
            data = json.loads(line)
            source_text = (data.get("source_text") or data.get("english_text") or "").strip()
            translated_text = (data.get("translated_text") or data.get("japanese_text") or "").strip()
            if not source_text and not translated_text:
                continue
            index += 1
            start_time = _format_srt_time(data.get("start_time"))
            end_time = _format_srt_time(data.get("end_time") if data.get("end_time") is not None else data.get("start_time"))
            block_lines = [str(index), f"{start_time} --> {end_time}"]
            if source_text:
                block_lines.append(source_text)
            if translated_text:
                block_lines.append(translated_text)
            blocks.append("\n".join(block_lines))

        if not blocks:
            return
        srt_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def _format_srt_time(value: float | None) -> str:
    total_ms = max(0, int(round((value or 0.0) * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"
