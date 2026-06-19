from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.state import AppSettings
from setup.dependency_manager import SetupManager


@dataclass
class TaskRequest:
    kind: str
    payload: str


class SetupWorker(QObject):
    progress = Signal(str)
    finished = Signal(bool, str)

    def __init__(self, manager: SetupManager, settings: AppSettings, request: TaskRequest) -> None:
        super().__init__()
        self._manager = manager
        self._settings = settings
        self._request = request

    def run(self) -> None:
        try:
            if self._request.kind == "existing_whisper_executable":
                path = self._manager.apply_existing_whisper_executable(self._settings, self._request.payload)
                self.finished.emit(True, f"既存 whisper.cpp 実行ファイルを設定: {path}")
                return
            if self._request.kind == "whisper_package":
                package = self._manager.apply_whisper_package(self._settings, self._request.payload)
                if package is None:
                    raise RuntimeError("選択した whisper.cpp パッケージ定義が見つかりません。")
                exe_path = self._manager.download_whisper_package(package, self.progress.emit)
                self._settings.transcription.executable_path = str(exe_path)
                self.finished.emit(True, "whisper.cpp 実行ファイル取得完了")
                return
            if self._request.kind == "whisper_model":
                model = self._manager.apply_whisper_model(self._settings, self._request.payload)
                if model is None:
                    raise RuntimeError("選択した Whisper モデル定義が見つかりません。")
                self._manager.download_whisper_model(model, self.progress.emit)
                self.finished.emit(True, "Whisper モデル取得完了")
                return
            if self._request.kind == "japanese_voice_setup":
                self._setup_japanese_voice_profile()
                self.finished.emit(True, "日本語音声向けセットアップ完了")
                return
            if self._request.kind == "ollama_model":
                self._manager.apply_ollama_model(self._settings, self._request.payload)
                self._manager.pull_ollama_model(self._request.payload, self.progress.emit)
                self.finished.emit(True, "Ollama モデル取得完了")
                return
            raise RuntimeError("未知のセットアップ要求です。")
        except Exception as exc:
            self.finished.emit(False, str(exc))

    def _setup_japanese_voice_profile(self) -> None:
        self._settings.transcription.language = "ja"
        self._settings.translation.target_language = "en"

        executable_path = self._settings.transcription.executable_path.strip()
        if not executable_path or not Path(executable_path).exists():
            package = self._manager.apply_whisper_package(self._settings, "windows-x64-cpu")
            if package is None:
                raise RuntimeError("日本語音声向けの whisper.cpp パッケージ定義が見つかりません。")
            self.progress.emit("日本語音声向けの whisper.cpp 実行ファイルを取得します。")
            exe_path = self._manager.download_whisper_package(package, self.progress.emit)
            self._settings.transcription.executable_path = str(exe_path)

        desired_model_id = "medium"
        desired_model_path = self._manager.root_dir / "models" / "ggml-medium.bin"
        if not desired_model_path.exists():
            model = self._manager.apply_whisper_model(self._settings, desired_model_id)
            if model is None:
                raise RuntimeError("日本語音声向けの Whisper モデル定義が見つかりません。")
            self.progress.emit("日本語音声向けの Whisper モデルを取得します。")
            downloaded_model = self._manager.download_whisper_model(model, self.progress.emit)
            self._settings.transcription.model = model["id"]
            self._settings.transcription.model_path = str(downloaded_model)
        else:
            self._settings.transcription.model = desired_model_id
            self._settings.transcription.model_path = str(desired_model_path)


class SetupDialog(QDialog):
    def __init__(self, manager: SetupManager, settings: AppSettings, parent=None, auto_task: str | None = None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._settings = settings
        self._auto_task = auto_task
        self._auto_task_started = False
        self._thread: QThread | None = None
        self._worker: SetupWorker | None = None

        self.setWindowTitle("初回セットアップ")
        self.resize(640, 760)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.addWidget(QLabel("不足している外部依存をここで取得できます。重いモデルは EXE に同梱せず、初回セットアップで取得します。"))
        content_layout.addWidget(self._build_status_group())
        content_layout.addWidget(self._build_diagnostics_group())
        content_layout.addWidget(self._build_whisper_existing_group())
        content_layout.addWidget(self._build_whisper_package_group())
        content_layout.addWidget(self._build_whisper_group())
        content_layout.addWidget(self._build_ollama_group())
        content_layout.addWidget(self._build_log_group())
        content_layout.addLayout(self._build_actions())
        content_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)

        layout = QVBoxLayout(self)
        layout.addWidget(scroll)

        self.refresh_status()
        if self._auto_task:
            QTimer.singleShot(0, self._run_auto_task)

    def start_auto_task(self, auto_task: str) -> None:
        self._auto_task = auto_task
        QTimer.singleShot(0, self._run_auto_task)

    def _build_status_group(self) -> QGroupBox:
        group = QGroupBox("依存状態")
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout = QVBoxLayout()
        layout.addWidget(self.status_label)
        group.setLayout(layout)
        return group

    def _build_diagnostics_group(self) -> QGroupBox:
        group = QGroupBox("起動診断")
        layout = QVBoxLayout()
        self.diagnostics_view = QPlainTextEdit()
        self.diagnostics_view.setReadOnly(True)
        self.diagnostics_view.setMaximumBlockCount(200)
        self.diagnostics_view.setPlaceholderText("初回起動時の診断結果が表示されます。")
        self.diagnostics_view.setFixedHeight(180)
        layout.addWidget(self.diagnostics_view)
        group.setLayout(layout)
        return group

    def _build_whisper_existing_group(self) -> QGroupBox:
        group = QGroupBox("既存の whisper.cpp 実行ファイル")
        layout = QFormLayout()
        self.whisper_existing_combo = QComboBox()
        self.whisper_existing_button = QPushButton("既存 exe を使う")
        self.whisper_existing_button.clicked.connect(self._use_existing_whisper_executable)
        layout.addRow("検出候補", self.whisper_existing_combo)
        layout.addRow(self.whisper_existing_button)
        group.setLayout(layout)
        return group

    def _build_whisper_package_group(self) -> QGroupBox:
        group = QGroupBox("whisper.cpp 実行ファイルを取得")
        layout = QFormLayout()
        self.whisper_package_combo = QComboBox()
        for item in self._manager.get_whisper_package_options():
            self.whisper_package_combo.addItem(item.get("label", item["id"]), item["id"])
        self.whisper_package_button = QPushButton("whisper.cpp 取得")
        self.whisper_package_button.clicked.connect(self._download_whisper_package)
        layout.addRow("取得候補", self.whisper_package_combo)
        layout.addRow(self.whisper_package_button)
        group.setLayout(layout)
        return group

    def _build_whisper_group(self) -> QGroupBox:
        group = QGroupBox("Whisper モデル")
        layout = QFormLayout()
        self.whisper_combo = QComboBox()
        for item in self._manager.get_whisper_model_options():
            self.whisper_combo.addItem(item.get("label", item["id"]), item["id"])
        self.whisper_auto_button = QPushButton("日本語音声向けにまとめて取得")
        self.whisper_button = QPushButton("Whisper モデル取得")
        self.whisper_auto_button.clicked.connect(self._setup_japanese_voice_profile)
        self.whisper_button.clicked.connect(self._download_whisper_model)
        layout.addRow("取得候補", self.whisper_combo)
        layout.addRow(self.whisper_auto_button)
        layout.addRow(self.whisper_button)
        group.setLayout(layout)
        return group

    def _build_ollama_group(self) -> QGroupBox:
        group = QGroupBox("Ollama モデル")
        layout = QFormLayout()
        self.ollama_combo = QComboBox()
        for item in self._manager.get_ollama_model_options():
            self.ollama_combo.addItem(item.get("label", item["id"]), item["id"])
        self.ollama_button = QPushButton("Ollama モデル取得")
        self.ollama_check_button = QPushButton("Ollama 接続確認")
        self.ollama_button.clicked.connect(self._pull_ollama_model)
        self.ollama_check_button.clicked.connect(self._check_ollama_connection)
        layout.addRow("取得候補", self.ollama_combo)
        layout.addRow(self.ollama_button)
        layout.addRow(self.ollama_check_button)
        group.setLayout(layout)
        return group

    def _build_log_group(self) -> QGroupBox:
        group = QGroupBox("セットアップログ")
        layout = QVBoxLayout()
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view)
        group.setLayout(layout)
        return group

    def _build_actions(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        self.refresh_button = QPushButton("状態再確認")
        self.refresh_button.clicked.connect(self.refresh_status)
        self.continue_button = QPushButton("アプリを開始")
        self.continue_button.clicked.connect(self.accept)
        self.cancel_button = QPushButton("終了")
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.continue_button)
        layout.addWidget(self.cancel_button)
        return layout

    def refresh_status(self) -> None:
        existing = self._manager.find_existing_whisper_executables()
        current = self._settings.transcription.executable_path.strip()
        self.whisper_existing_combo.clear()
        for path in existing:
            label = str(path)
            if current and str(path) == current:
                label = f"{label} (Current)"
            self.whisper_existing_combo.addItem(label, str(path))
        self.whisper_existing_button.setEnabled(bool(existing))

        missing = self._manager.get_missing_dependencies(self._settings)
        status_lines = []
        for item in self._manager.get_dependency_status(self._settings):
            marker = "OK" if item.ok else "NG"
            status_lines.append(f"[{marker}] {item.title}: {item.detail}")
        ollama_ok = self._manager.is_ollama_server_available(self._settings.translation.host)
        status_lines.append(f"[{'OK' if ollama_ok else 'NG'}] Ollama 接続先: {self._settings.translation.host}")
        if existing:
            status_lines.append(f"検出済み whisper-cli.exe: {len(existing)} 件")
        self.status_label.setText("\n".join(status_lines) if status_lines else "依存チェック対象なし")
        self._refresh_diagnostics_panel(existing, ollama_ok, missing)
        self.continue_button.setEnabled(not missing)

    def _use_existing_whisper_executable(self) -> None:
        executable_path = str(self.whisper_existing_combo.currentData())
        if not executable_path:
            return
        self._start_task(TaskRequest(kind="existing_whisper_executable", payload=executable_path))

    def _download_whisper_package(self) -> None:
        package_id = str(self.whisper_package_combo.currentData())
        self._start_task(TaskRequest(kind="whisper_package", payload=package_id))

    def _download_whisper_model(self) -> None:
        model_id = str(self.whisper_combo.currentData())
        self._start_task(TaskRequest(kind="whisper_model", payload=model_id))

    def _setup_japanese_voice_profile(self) -> None:
        self._start_task(TaskRequest(kind="japanese_voice_setup", payload=""))

    def _pull_ollama_model(self) -> None:
        model_id = str(self.ollama_combo.currentData())
        self._start_task(TaskRequest(kind="ollama_model", payload=model_id))

    def _check_ollama_connection(self) -> None:
        host = self._settings.translation.host.strip()
        if self._manager.is_ollama_server_available(host):
            self._append_log(f"Ollama 接続確認 OK: {host}")
            return
        ollama_cmd = self._manager.find_ollama_command()
        if ollama_cmd is None:
            self._append_log("Ollama コマンドが見つかりません。")
            return
        self._append_log(f"Ollama は未起動です: {host}")
        self._append_log(f"起動コマンド候補: {ollama_cmd} serve")

    def _start_task(self, request: TaskRequest) -> None:
        if self._thread is not None:
            return
        self._set_busy(True)
        self._thread = QThread(self)
        self._worker = SetupWorker(self._manager, self._settings, request)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._append_log)
        self._worker.finished.connect(self._finish_task)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.finished.connect(self._clear_task_handles)
        self._thread.start()

    def _finish_task(self, success: bool, message: str) -> None:
        self._append_log(message)
        if not success:
            self._append_log("セットアップに失敗しました。")
        self.refresh_status()
        if success and self._auto_task and not self._manager.get_missing_dependencies(self._settings):
            self.accept()
        self._set_busy(False)

    def _clear_task_handles(self) -> None:
        self._thread = None
        self._worker = None

    def _append_log(self, message: str) -> None:
        if not message:
            return
        self.log_view.appendPlainText(message)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _refresh_diagnostics_panel(self, existing: list[Path], ollama_ok: bool, missing: list) -> None:
        lines = [
            f"更新時刻: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"whisper.cpp 実行ファイル: {'検出' if existing else '未検出'}",
            f"Ollama 接続: {'OK' if ollama_ok else 'NG'}",
            f"不足依存: {len(missing)} 件",
            "操作ガイド:",
            "- まず Ollama 接続を確認",
            "- 次に Whisper 実行ファイルとモデルを選択",
            "- その後にアプリを開始",
        ]
        if missing:
            lines.append("不足依存の内訳:")
            for item in missing:
                lines.append(f"- {item.title}: {item.detail}")
        self.diagnostics_view.setPlainText("\n".join(lines))

    def _set_busy(self, busy: bool) -> None:
        self.whisper_existing_button.setEnabled(not busy and self.whisper_existing_combo.count() > 0)
        self.whisper_package_button.setEnabled(not busy)
        self.whisper_auto_button.setEnabled(not busy)
        self.whisper_button.setEnabled(not busy)
        self.ollama_button.setEnabled(not busy)
        self.ollama_check_button.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy)
        self.continue_button.setEnabled(False if busy else not self._manager.get_missing_dependencies(self._settings))

    def _run_auto_task(self) -> None:
        if self._auto_task_started or self._auto_task is None:
            return
        self._auto_task_started = True
        self._append_log("日本語音声向けの自動セットアップを開始します。")
        self._start_task(TaskRequest(kind=self._auto_task, payload=""))
