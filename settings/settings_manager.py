from __future__ import annotations

import json
from pathlib import Path

from app.state import (
    AppSettings,
    AudioSettings,
    LoggingSettings,
    OverlaySettings,
    TranscriptionSettings,
    TranslationSettings,
)


class SettingsManager:
    def __init__(self, root_dir: Path, resource_dir: Path | None = None) -> None:
        self.root_dir = root_dir
        self.resource_dir = resource_dir or root_dir
        self.config_dir = root_dir / "config"
        self.default_path = self.resource_dir / "config" / "default_settings.json"
        self.user_path = self.config_dir / "user_settings.json"

    def load(self) -> AppSettings:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        default_data = self._read_json(self.default_path)
        if not self.user_path.exists():
            self.user_path.write_text(
                json.dumps(default_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        user_data = self._read_json(self.user_path)
        merged = _deep_merge(default_data, user_data)
        return _settings_from_dict(merged)

    def save(self, settings: AppSettings) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.user_path.write_text(
            json.dumps(settings.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _read_json(path: Path) -> dict:
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))


def _deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _settings_from_dict(data: dict) -> AppSettings:
    return AppSettings(
        overlay=OverlaySettings(**data.get("overlay", {})),
        audio=AudioSettings(**data.get("audio", {})),
        transcription=TranscriptionSettings(**data.get("transcription", {})),
        translation=TranslationSettings(**data.get("translation", {})),
        logging=LoggingSettings(**data.get("logging", {})),
    )
