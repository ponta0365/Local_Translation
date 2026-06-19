from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QVBoxLayout, QWidget

from app.state import OverlaySettings, SubtitleEntry
from overlay.subtitle_widget import SubtitleWidget


class OverlayWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.current_entry = SubtitleEntry()
        self._drag_offset: QPoint | None = None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("Subtitle Overlay")

        self.subtitle_widget = SubtitleWidget()
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.subtitle_widget)
        self.setLayout(layout)

    def apply_settings(self, settings: OverlaySettings) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if settings.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, settings.click_through)
        self.subtitle_widget.apply_settings(settings)
        self.resize(settings.width, self.sizeHint().height())
        self.move(settings.position_x, settings.position_y)
        if settings.show_overlay:
            self.show()
        else:
            self.hide()

    def update_subtitle(self, entry: SubtitleEntry, settings: OverlaySettings) -> None:
        self.current_entry = entry
        self.subtitle_widget.update_content(entry, settings)
        self.resize(settings.width, self.sizeHint().height())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
