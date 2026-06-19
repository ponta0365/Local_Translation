from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from app.state import OverlaySettings, SubtitleEntry


class SubtitleWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.source_label = QLabel()
        self.translated_label = QLabel()

        for label in (self.source_label, self.translated_label):
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.addWidget(self.source_label)
        layout.addWidget(self.translated_label)
        self.setLayout(layout)

    def apply_settings(self, settings: OverlaySettings) -> None:
        spacing = max(0, int(settings.font_size_japanese * max(0.1, settings.line_spacing - 1.0)))
        self.layout().setSpacing(spacing)
        bg = _hex_to_rgba(settings.background_color, settings.background_opacity)
        self.setStyleSheet(
            f"""
            QWidget {{
                background-color: {bg};
                border-radius: 16px;
            }}
            QLabel {{
                background: transparent;
            }}
            """
        )
        self.source_label.setStyleSheet(
            f"color: {settings.text_color_english}; font-size: {settings.font_size_english}px; font-family: '{settings.font_family_english}';"
        )
        self.translated_label.setStyleSheet(
            f"color: {settings.text_color_japanese}; font-size: {settings.font_size_japanese}px; font-family: '{settings.font_family_japanese}';"
        )
        self._apply_line_limits(settings)

    def update_content(self, entry: SubtitleEntry, settings: OverlaySettings) -> None:
        self.source_label.setVisible(settings.show_english)
        self.translated_label.setVisible(settings.show_japanese)
        self.source_label.setText(entry.source_text)
        self.translated_label.setText(entry.translated_text)

    def _apply_line_limits(self, settings: OverlaySettings) -> None:
        english_font = QFont(settings.font_family_english, settings.font_size_english)
        japanese_font = QFont(settings.font_family_japanese, settings.font_size_japanese)
        english_metrics = QFontMetrics(english_font)
        japanese_metrics = QFontMetrics(japanese_font)
        max_height_english = int(english_metrics.lineSpacing() * settings.max_lines * settings.line_spacing)
        max_height_japanese = int(japanese_metrics.lineSpacing() * settings.max_lines * settings.line_spacing)
        self.source_label.setMaximumHeight(max_height_english)
        self.translated_label.setMaximumHeight(max_height_japanese)


def _hex_to_rgba(color: str, opacity: float) -> str:
    value = color.lstrip("#")
    if len(value) != 6:
        value = "000000"
    red = int(value[0:2], 16)
    green = int(value[2:4], 16)
    blue = int(value[4:6], 16)
    alpha = max(0.0, min(1.0, opacity))
    return f"rgba({red}, {green}, {blue}, {alpha:.3f})"
