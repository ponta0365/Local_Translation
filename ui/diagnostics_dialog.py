from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit, QPushButton, QVBoxLayout, QHBoxLayout


class DiagnosticsDialog(QDialog):
    def __init__(
        self,
        snapshot_provider: Callable[[], dict],
        export_callback: Callable[[], None],
        copy_callback: Callable[[], None],
        open_log_folder_callback: Callable[[], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._snapshot_provider = snapshot_provider
        self._export_callback = export_callback
        self._copy_callback = copy_callback
        self._open_log_folder_callback = open_log_folder_callback

        self.setWindowTitle("診断")
        self.resize(760, 620)

        layout = QVBoxLayout(self)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setPlaceholderText("診断情報がここに表示されます。")

        self.refresh_button = QPushButton("更新")
        self.export_button = QPushButton("JSON 保存")
        self.copy_button = QPushButton("コピー")
        self.open_log_button = QPushButton("ログフォルダを開く")
        self.close_button = QPushButton("閉じる")

        self.refresh_button.clicked.connect(self.refresh)
        self.export_button.clicked.connect(self._export_callback)
        self.copy_button.clicked.connect(self._copy_callback)
        self.open_log_button.clicked.connect(self._open_log_folder_callback)
        self.close_button.clicked.connect(self.accept)

        button_row = QHBoxLayout()
        button_row.addWidget(self.refresh_button)
        button_row.addWidget(self.export_button)
        button_row.addWidget(self.copy_button)
        button_row.addWidget(self.open_log_button)
        button_row.addStretch(1)
        button_row.addWidget(self.close_button)

        layout.addWidget(self.view)
        layout.addLayout(button_row)

        self.refresh()

    def refresh(self) -> None:
        snapshot = self._snapshot_provider()
        self.view.setPlainText(_format_snapshot(snapshot))
        scrollbar = self.view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())


def _format_snapshot(snapshot: dict) -> str:
    lines: list[str] = []
    lines.append(f"生成時刻: {snapshot.get('generated_at', '')}")
    lines.append(f"ログ: {snapshot.get('log_path', '')}")
    lines.append(f"実行状態: {snapshot.get('runtime_status', '')}")
    environment = snapshot.get("environment") or {}
    if environment:
        lines.append("起動環境:")
        lines.extend(f"- {key}: {value}" for key, value in environment.items())
    dependencies = snapshot.get("dependencies") or []
    if dependencies:
        lines.append("依存状態:")
        for item in dependencies:
            lines.append(f"- [{item.get('status', '')}] {item.get('title', '')}: {item.get('detail', '')}")
    summary = snapshot.get("summary") or []
    if summary:
        lines.append("要約:")
        lines.extend(f"- {line}" for line in summary)
    recent = snapshot.get("recent") or []
    if recent:
        lines.append("最新ログ:")
        lines.extend(f"- {line}" for line in recent)
    return "\n".join(lines)
