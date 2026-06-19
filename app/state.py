from __future__ import annotations

from dataclasses import asdict, dataclass, field


DEFAULT_AUDIO_CHUNK_SECONDS = 2.0
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_TRANSCRIPTION_LANGUAGE = "ja"
DEFAULT_TRANSCRIPTION_MODEL = "small"
DEFAULT_TRANSLATION_MODEL = "translategemma:4b"
DEFAULT_TRANSLATION_TARGET_LANGUAGE = "en"


@dataclass
class OverlaySettings:
    show_overlay: bool = True
    show_english: bool = True
    show_japanese: bool = True
    font_size_english: int = 24
    font_size_japanese: int = 28
    font_family_english: str = "Segoe UI"
    font_family_japanese: str = "Yu Gothic UI"
    text_color_english: str = "#FFFFFF"
    text_color_japanese: str = "#FFF2A8"
    background_color: str = "#000000"
    background_opacity: float = 0.55
    width: int = 1200
    max_lines: int = 4
    line_spacing: float = 1.15
    position_x: int = 200
    position_y: int = 800
    click_through: bool = False
    always_on_top: bool = True


@dataclass
class AudioSettings:
    sample_rate: int = 16000
    channels: int = 1
    chunk_seconds: float = DEFAULT_AUDIO_CHUNK_SECONDS
    capture_source_mode: str = "loopback"
    capture_device_id: str = ""
    output_device_id: str = ""


@dataclass
class TranscriptionSettings:
    engine: str = "whisper_cpp"
    model: str = DEFAULT_TRANSCRIPTION_MODEL
    language: str = DEFAULT_TRANSCRIPTION_LANGUAGE
    executable_path: str = ""
    model_path: str = ""
    enabled: bool = True
    beam_size: int = 1
    aggressive_filter: bool = False


@dataclass
class TranslationSettings:
    engine: str = "ollama"
    model: str = DEFAULT_TRANSLATION_MODEL
    temperature: float = 0.2
    enabled: bool = True
    host: str = DEFAULT_OLLAMA_HOST
    target_language: str = DEFAULT_TRANSLATION_TARGET_LANGUAGE


@dataclass
class LoggingSettings:
    enabled: bool = True
    save_history: bool = True
    save_srt: bool = False


@dataclass
class AppSettings:
    overlay: OverlaySettings = field(default_factory=OverlaySettings)
    audio: AudioSettings = field(default_factory=AudioSettings)
    transcription: TranscriptionSettings = field(default_factory=TranscriptionSettings)
    translation: TranslationSettings = field(default_factory=TranslationSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SubtitleEntry:
    source_text: str = ""
    translated_text: str = ""
    source_language: str = ""
    target_language: str = ""
    start_time: float | None = None
    end_time: float | None = None
