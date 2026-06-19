from __future__ import annotations

import math
import os
import json
import platform
import socket
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QProgressBar,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.state import (
    AppSettings,
    AudioSettings,
    DEFAULT_OLLAMA_HOST,
    DEFAULT_TRANSCRIPTION_MODEL,
    DEFAULT_TRANSLATION_TARGET_LANGUAGE,
    LoggingSettings,
    OverlaySettings,
    SubtitleEntry,
    TranscriptionSettings,
    TranslationSettings,
)
from audio.capture import default_capture_device_name, list_capture_devices, list_output_devices


def _whisper_search_roots(root_dir: Path) -> list[Path]:
    return [
        Path("D:/AI/whisper.cpp_20260620"),
        Path("D:/AI/whisper.cpp令和8年6月20日(土)更新版"),
        root_dir / "whisper.cpp",
        Path("D:/AI/whisper.cpp"),
    ]


def _whisper_model_dirs(root_dir: Path) -> list[Path]:
    return [root / "models" for root in _whisper_search_roots(root_dir)] + [root_dir / "models"]


def _describe_whisper_executable(path: str) -> str:
    normalized = str(Path(path)).replace("\\", "/").lower()
    if not normalized:
        return "未設定"
    if "20260620" in normalized or "令和8年6月20日" in normalized:
        return "2026-06-20 更新版"
    if "whisper.cpp" in normalized:
        return "既定版"
    return "外部配置"


class SettingsWindow(QWidget):
    settings_changed = Signal(AppSettings)
    save_requested = Signal()
    test_requested = Signal()
    start_requested = Signal()
    stop_requested = Signal()
    retry_translation_requested = Signal()
    test_audio_record_requested = Signal()
    test_audio_playback_requested = Signal()
    test_audio_input_requested = Signal()
    open_setup_requested = Signal()
    open_advanced_settings_requested = Signal()
    export_diagnostics_requested = Signal()
    copy_diagnostics_requested = Signal()
    open_diagnostics_dialog_requested = Signal()

    def __init__(self, root_dir: Path) -> None:
        super().__init__()
        self.setWindowTitle("字幕オーバーレイ設定")
        self.setMinimumWidth(920)
        self.resize(960, 1040)
        self._building = False
        self._current_settings = AppSettings()
        self._root_dir = root_dir
        self._model_candidates = self._discover_model_candidates()
        self._translation_model_candidates = self._discover_translation_model_candidates()
        self._capture_device_mode = "loopback"

        content = QWidget()
        root_layout = QVBoxLayout(content)
        root_layout.addWidget(QLabel("Phase 5 設定"))
        root_layout.addWidget(self._build_runtime_group())
        root_layout.addWidget(self._build_audio_group())
        root_layout.addWidget(self._build_transcription_group())
        root_layout.addWidget(self._build_translation_group())
        self._overlay_group = self._build_overlay_group()
        self._logging_group = self._build_logging_group()
        self._diagnostics_group = self._build_diagnostics_group()
        self._history_group = self._build_history_group()
        root_layout.addStretch(1)
        root_layout.addLayout(self._build_actions())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)

        outer_layout = QVBoxLayout()
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.addWidget(scroll)
        self.setLayout(outer_layout)

    def _build_runtime_group(self) -> QGroupBox:
        group = QGroupBox("実行状態")
        layout = QVBoxLayout()
        self.runtime_status = QLabel("待機中")
        self.runtime_status.setWordWrap(True)
        self.translation_runtime_host = QLabel("翻訳先: 未設定")
        self.translation_runtime_host.setWordWrap(True)
        self.start_button = QPushButton("開始")
        self.stop_button = QPushButton("停止")
        self.retry_translation_button = QPushButton("翻訳再試行")
        self.stop_button.setEnabled(False)
        self.retry_translation_button.setEnabled(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.retry_translation_button)

        self.start_button.clicked.connect(self.start_requested.emit)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.retry_translation_button.clicked.connect(self.retry_translation_requested.emit)

        layout.addWidget(self.runtime_status)
        layout.addWidget(self.translation_runtime_host)
        layout.addLayout(buttons)
        group.setLayout(layout)
        return group

    def _build_audio_group(self) -> QGroupBox:
        group = QGroupBox("音声")
        form = QFormLayout()

        self.audio_capture_mode = QComboBox()
        self.audio_capture_mode.addItem("スピーカー(ループバック)", "loopback")
        self.audio_capture_mode.addItem("マイク", "microphone")
        self.audio_capture_device = QComboBox()
        self.audio_capture_device_refresh_button = QPushButton("一覧更新")
        self.audio_capture_source_label = QLabel("取得元: 未設定")
        self.audio_test_file_label = QLabel("録音WAV: 未作成")
        self.audio_test_file_label.setWordWrap(True)
        self.audio_input_level = QProgressBar()
        self.audio_input_level.setRange(0, 100)
        self.audio_input_level.setTextVisible(False)
        self.audio_input_level.setValue(0)
        self.audio_input_level_label = QLabel("入力レベル: 0%")

        self.audio_output_device = QComboBox()
        self.audio_output_device_refresh_button = QPushButton("一覧更新")
        self.audio_record_test_button = QPushButton("テスト録音")
        self.audio_output_test_button = QPushButton("テスト再生")
        self.audio_input_test_button = QPushButton("入力テスト")
        self.sample_rate = QSpinBox()
        self.sample_rate.setRange(8000, 48000)
        self.sample_rate.setSingleStep(1000)

        self.channels = QSpinBox()
        self.channels.setRange(1, 2)

        self.chunk_seconds = QDoubleSpinBox()
        self.chunk_seconds.setRange(1.0, 5.0)
        self.chunk_seconds.setSingleStep(0.5)
        self.chunk_seconds.setDecimals(1)

        self._refresh_audio_capture_devices()
        self._refresh_audio_output_devices()

        capture_row_widget = QWidget()
        capture_row = QHBoxLayout(capture_row_widget)
        capture_row.setContentsMargins(0, 0, 0, 0)
        capture_row.addWidget(self.audio_capture_mode)
        capture_row.addWidget(self.audio_capture_device)
        capture_row.addWidget(self.audio_capture_device_refresh_button)

        output_row_widget = QWidget()
        output_row = QHBoxLayout(output_row_widget)
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.addWidget(self.audio_output_device)
        output_row.addWidget(self.audio_output_device_refresh_button)
        output_row.addWidget(self.audio_record_test_button)
        output_row.addWidget(self.audio_output_test_button)
        output_row.addWidget(self.audio_input_test_button)

        form.addRow("サンプルレート", self.sample_rate)
        form.addRow("チャンネル数", self.channels)
        form.addRow("チャンク秒数", self.chunk_seconds)
        form.addRow("音声取得元", capture_row_widget)
        form.addRow("現在の取得元", self.audio_capture_source_label)
        form.addRow("録音WAV", self.audio_test_file_label)
        form.addRow("テスト再生先", output_row_widget)
        group.setLayout(form)

        self.audio_capture_mode.currentIndexChanged.connect(self._refresh_audio_capture_devices)
        self.audio_capture_device_refresh_button.clicked.connect(self._refresh_audio_capture_devices)
        self.audio_output_device_refresh_button.clicked.connect(self._refresh_audio_output_devices)
        self.audio_record_test_button.clicked.connect(self.test_audio_record_requested.emit)
        self.audio_output_test_button.clicked.connect(self.test_audio_playback_requested.emit)
        self.audio_input_test_button.clicked.connect(self.test_audio_input_requested.emit)
        self.audio_capture_device.currentIndexChanged.connect(self._emit_settings)
        self.audio_output_device.currentIndexChanged.connect(self._emit_settings)
        for control in (self.sample_rate, self.channels, self.chunk_seconds):
            self._connect_change(control)
        form.addRow(self.audio_input_level_label, self.audio_input_level)
        return group

    def _build_transcription_group(self) -> QGroupBox:
        group = QGroupBox("文字起こし")
        form = QFormLayout()

        self.transcription_enabled = QCheckBox("whisper.cpp を使う")
        self.transcription_enabled.setChecked(True)
        self.transcription_workflow_preset = QComboBox()
        self.transcription_workflow_preset.addItem("手動指定", "")
        for preset in self._transcription_profile_definitions():
            self.transcription_workflow_preset.addItem(preset["label"], preset["key"])
        self.transcription_model_preset = QComboBox()
        self.transcription_model_preset.addItem("手動指定", "")
        for label, path in self._model_candidates:
            self.transcription_model_preset.addItem(label, path)
        self.transcription_model = QLineEdit()
        self.transcription_language = QLineEdit()
        self.transcription_language.setPlaceholderText("ja / en / auto")
        self.transcription_executable_path = QLineEdit()
        self.whisper_version_label = QLabel("whisper.cpp 版: 未設定")
        self.transcription_model_path = QLineEdit()
        self.transcription_model_path.setPlaceholderText("未取得ならセットアップで ggml-small.bin を入手")
        self.transcription_beam_size = QSpinBox()
        self.transcription_beam_size.setRange(1, 10)
        self.transcription_aggressive_filter = QCheckBox("ノイズ短文フィルタを強める")

        form.addRow(self.transcription_enabled)
        form.addRow("文字起こしプリセット", self.transcription_workflow_preset)
        form.addRow("モデル候補", self.transcription_model_preset)
        form.addRow("モデル名", self.transcription_model)
        form.addRow("言語", self.transcription_language)
        form.addRow("実行ファイル", self.transcription_executable_path)
        form.addRow("whisper.cpp 版", self.whisper_version_label)
        form.addRow("モデルファイル", self.transcription_model_path)
        form.addRow("Beam Size", self.transcription_beam_size)
        form.addRow(self.transcription_aggressive_filter)
        group.setLayout(form)

        self.transcription_model_preset.currentIndexChanged.connect(self._apply_selected_model_preset)
        self.transcription_workflow_preset.currentIndexChanged.connect(self._apply_selected_transcription_workflow)

        for control in (
            self.transcription_enabled,
            self.transcription_workflow_preset,
            self.transcription_model,
            self.transcription_language,
            self.transcription_executable_path,
            self.transcription_model_path,
            self.transcription_beam_size,
            self.transcription_aggressive_filter,
        ):
            self._connect_change(control)
        return group

    def _build_translation_group(self) -> QGroupBox:
        group = QGroupBox("翻訳")
        form = QFormLayout()

        self.translation_enabled = QCheckBox("Ollama で翻訳する")
        self.translation_enabled.setChecked(True)
        self.translation_model_preset = QComboBox()
        self.translation_model_preset.addItem("手動指定", "")
        for label, model_name in self._translation_model_candidates:
            self.translation_model_preset.addItem(label, model_name)
        self.translation_model = QLineEdit()
        self.translation_host = QLineEdit()
        self.translation_target_language = QLineEdit()
        self.translation_target_language.setPlaceholderText("ja / en")
        self.translation_temperature = QDoubleSpinBox()
        self.translation_temperature.setRange(0.0, 1.5)
        self.translation_temperature.setSingleStep(0.1)
        self.translation_temperature.setDecimals(2)

        form.addRow(self.translation_enabled)
        form.addRow("翻訳モデル候補", self.translation_model_preset)
        form.addRow("翻訳モデル", self.translation_model)
        form.addRow("Ollama Host", self.translation_host)
        form.addRow("翻訳先言語", self.translation_target_language)
        form.addRow("Temperature", self.translation_temperature)
        group.setLayout(form)

        self.translation_model_preset.currentIndexChanged.connect(self._apply_selected_translation_model)

        for control in (
            self.translation_enabled,
            self.translation_model,
            self.translation_host,
            self.translation_target_language,
            self.translation_temperature,
        ):
            self._connect_change(control)
        return group

    def _build_overlay_group(self) -> QGroupBox:
        group = QGroupBox("オーバーレイ")
        form = QFormLayout()

        self.show_overlay = QCheckBox("表示する")
        self.show_english = QCheckBox("原文を表示")
        self.show_japanese = QCheckBox("翻訳を表示")
        self.click_through = QCheckBox("クリック透過")
        self.always_on_top = QCheckBox("常に最前面")

        self.font_size_english = QSpinBox()
        self.font_size_english.setRange(10, 96)
        self.font_size_japanese = QSpinBox()
        self.font_size_japanese.setRange(10, 96)

        self.overlay_width = QSpinBox()
        self.overlay_width.setRange(300, 3000)
        self.max_lines = QSpinBox()
        self.max_lines.setRange(1, 10)
        self.position_x = QSpinBox()
        self.position_x.setRange(-5000, 5000)
        self.position_y = QSpinBox()
        self.position_y.setRange(-5000, 5000)

        self.line_spacing = QDoubleSpinBox()
        self.line_spacing.setRange(0.8, 2.5)
        self.line_spacing.setSingleStep(0.05)
        self.line_spacing.setDecimals(2)

        self.background_opacity = QDoubleSpinBox()
        self.background_opacity.setRange(0.05, 1.0)
        self.background_opacity.setSingleStep(0.05)
        self.background_opacity.setDecimals(2)

        self.font_family_english = QLineEdit()
        self.font_family_japanese = QLineEdit()
        self.text_color_english = QLineEdit()
        self.text_color_japanese = QLineEdit()
        self.background_color = QLineEdit()

        form.addRow(self.show_overlay)
        form.addRow(self.show_english)
        form.addRow(self.show_japanese)
        form.addRow(self.click_through)
        form.addRow(self.always_on_top)
        form.addRow("原文フォントサイズ", self.font_size_english)
        form.addRow("翻訳フォントサイズ", self.font_size_japanese)
        form.addRow("横幅", self.overlay_width)
        form.addRow("最大行数", self.max_lines)
        form.addRow("行間", self.line_spacing)
        form.addRow("背景透明度", self.background_opacity)
        form.addRow("位置 X", self.position_x)
        form.addRow("位置 Y", self.position_y)
        form.addRow("原文フォント", self.font_family_english)
        form.addRow("翻訳フォント", self.font_family_japanese)
        form.addRow("原文文字色", self.text_color_english)
        form.addRow("翻訳文字色", self.text_color_japanese)
        form.addRow("背景色", self.background_color)
        group.setLayout(form)

        controls = [
            self.show_overlay,
            self.show_english,
            self.show_japanese,
            self.click_through,
            self.always_on_top,
            self.font_size_english,
            self.font_size_japanese,
            self.overlay_width,
            self.max_lines,
            self.position_x,
            self.position_y,
            self.line_spacing,
            self.background_opacity,
            self.font_family_english,
            self.font_family_japanese,
            self.text_color_english,
            self.text_color_japanese,
            self.background_color,
        ]
        for control in controls:
            self._connect_change(control)

        return group

    def _build_logging_group(self) -> QGroupBox:
        group = QGroupBox("保存")
        form = QFormLayout()
        self.logging_enabled = QCheckBox("字幕保存を有効にする")
        self.logging_save_history = QCheckBox("字幕履歴を JSON Lines で保存")
        self.logging_save_srt = QCheckBox("SRT を保存")
        form.addRow(self.logging_enabled)
        form.addRow(self.logging_save_history)
        form.addRow(self.logging_save_srt)
        group.setLayout(form)
        for control in (self.logging_enabled, self.logging_save_history, self.logging_save_srt):
            self._connect_change(control)
        return group

    def _build_history_group(self) -> QGroupBox:
        group = QGroupBox("字幕履歴")
        layout = QVBoxLayout()
        self.history_view = QPlainTextEdit()
        self.history_view.setReadOnly(True)
        self.history_view.setMaximumBlockCount(200)
        self.history_view.setPlaceholderText("ここに最新の字幕履歴が表示されます。")
        self.history_view.setFixedHeight(180)
        layout.addWidget(self.history_view)
        group.setLayout(layout)
        return group

    def _build_diagnostics_group(self) -> QGroupBox:
        group = QGroupBox("診断")
        layout = QVBoxLayout()
        self.diagnostics_view = QPlainTextEdit()
        self.diagnostics_view.setReadOnly(True)
        self.diagnostics_view.setMaximumBlockCount(500)
        self.diagnostics_view.setPlaceholderText("起動診断と最近のログを表示します。")
        self.diagnostics_view.setFixedHeight(220)
        self.refresh_diagnostics_button = QPushButton("診断を更新")
        self.open_diagnostics_dialog_button = QPushButton("別ウィンドウで開く")
        self.open_setup_button = QPushButton("ダウンロード/セットアップ")
        self.open_log_folder_button = QPushButton("ログフォルダを開く")
        self.export_diagnostics_button = QPushButton("診断をJSON保存")
        self.copy_diagnostics_button = QPushButton("診断をコピー")
        self.refresh_diagnostics_button.clicked.connect(self.refresh_diagnostics)
        self.open_diagnostics_dialog_button.clicked.connect(self.open_diagnostics_dialog_requested.emit)
        self.open_setup_button.clicked.connect(self.open_setup_requested.emit)
        self.open_log_folder_button.clicked.connect(self.open_log_folder)
        self.export_diagnostics_button.clicked.connect(self.export_diagnostics_requested.emit)
        self.copy_diagnostics_button.clicked.connect(self.copy_diagnostics_requested.emit)
        top_buttons = QHBoxLayout()
        top_buttons.addWidget(self.refresh_diagnostics_button)
        top_buttons.addWidget(self.open_diagnostics_dialog_button)
        top_buttons.addWidget(self.open_setup_button)
        bottom_buttons = QHBoxLayout()
        bottom_buttons.addWidget(self.open_log_folder_button)
        bottom_buttons.addWidget(self.export_diagnostics_button)
        bottom_buttons.addWidget(self.copy_diagnostics_button)
        layout.addWidget(self.diagnostics_view)
        layout.addLayout(top_buttons)
        layout.addLayout(bottom_buttons)
        group.setLayout(layout)
        return group

    def _build_actions(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        test_button = QPushButton("テスト字幕")
        save_button = QPushButton("設定保存")
        advanced_button = QPushButton("詳細設定")
        close_button = QPushButton("閉じる")

        test_button.clicked.connect(self.test_requested.emit)
        save_button.clicked.connect(self.save_requested.emit)
        advanced_button.clicked.connect(self.open_advanced_settings_requested.emit)
        close_button.clicked.connect(self.close)

        layout.addWidget(test_button)
        layout.addWidget(save_button)
        layout.addWidget(advanced_button)
        layout.addWidget(close_button)
        return layout

    def set_settings(self, settings: AppSettings) -> None:
        self._building = True
        self._current_settings = settings
        overlay = settings.overlay
        audio = settings.audio
        transcription = settings.transcription
        translation = settings.translation
        logging_settings = settings.logging
        self.sample_rate.setValue(audio.sample_rate)
        self.channels.setValue(audio.channels)
        self.chunk_seconds.setValue(audio.chunk_seconds)
        self._select_audio_capture_mode(audio.capture_source_mode)
        self._select_audio_capture_device(audio.capture_device_id)
        self._sync_audio_capture_source_label()
        self.transcription_enabled.setChecked(transcription.enabled)
        self.transcription_model.setText(transcription.model)
        self.transcription_language.setText(transcription.language)
        self.transcription_executable_path.setText(transcription.executable_path)
        self.whisper_version_label.setText(f"whisper.cpp 版: {_describe_whisper_executable(transcription.executable_path)}")
        self.transcription_model_path.setText(transcription.model_path)
        self.transcription_beam_size.setValue(transcription.beam_size)
        self.transcription_aggressive_filter.setChecked(transcription.aggressive_filter)
        self.translation_enabled.setChecked(translation.enabled)
        self.translation_model.setText(translation.model)
        self.translation_host.setText(translation.host)
        self.translation_target_language.setText(translation.target_language)
        self.translation_temperature.setValue(translation.temperature)
        self._select_audio_output_device(audio.output_device_id)
        self._select_transcription_workflow_preset(
            transcription.language,
            transcription.model,
            transcription.beam_size,
            transcription.aggressive_filter,
            translation.enabled,
            translation.target_language,
            audio.chunk_seconds,
        )
        self._select_model_preset(transcription.model_path)
        self._select_translation_model_preset(translation.model)
        self.logging_enabled.setChecked(logging_settings.enabled)
        self.logging_save_history.setChecked(logging_settings.save_history)
        self.logging_save_srt.setChecked(logging_settings.save_srt)
        self.show_overlay.setChecked(overlay.show_overlay)
        self.show_english.setChecked(overlay.show_english)
        self.show_japanese.setChecked(overlay.show_japanese)
        self.click_through.setChecked(overlay.click_through)
        self.always_on_top.setChecked(overlay.always_on_top)
        self.font_size_english.setValue(overlay.font_size_english)
        self.font_size_japanese.setValue(overlay.font_size_japanese)
        self.overlay_width.setValue(overlay.width)
        self.max_lines.setValue(overlay.max_lines)
        self.position_x.setValue(overlay.position_x)
        self.position_y.setValue(overlay.position_y)
        self.line_spacing.setValue(overlay.line_spacing)
        self.background_opacity.setValue(overlay.background_opacity)
        self.font_family_english.setText(overlay.font_family_english)
        self.font_family_japanese.setText(overlay.font_family_japanese)
        self.text_color_english.setText(overlay.text_color_english)
        self.text_color_japanese.setText(overlay.text_color_japanese)
        self.background_color.setText(overlay.background_color)
        self._building = False

    def set_runtime_status(self, text: str) -> None:
        self.runtime_status.setText(text)

    def set_audio_level(self, rms_level: float) -> None:
        rms = max(0.0, float(rms_level))
        if rms <= 0.0:
            normalized = 0.0
        else:
            db = 20.0 * math.log10(max(rms, 1.0e-8))
            normalized = max(0.0, min(1.0, (db + 70.0) / 60.0))
        percent = int(normalized * 100)
        self.audio_input_level.setValue(percent)
        self.audio_input_level_label.setText(f"入力レベル: {percent}% / RMS {rms:.5f}")

    def set_audio_source(self, source_name: str) -> None:
        source = source_name.strip() if source_name else ""
        self.audio_capture_source_label.setText(f"取得元: {source or '未設定'}")

    def set_audio_test_file(self, wav_path: str) -> None:
        path = wav_path.strip() if wav_path else ""
        self.audio_test_file_label.setText(f"録音WAV: {path or '未作成'}")

    def _sync_audio_capture_source_label(self) -> None:
        label = self.audio_capture_mode.currentText().strip()
        device_label = self.audio_capture_device.currentText().strip()
        if device_label and device_label != "既定の取得元":
            label = f"{label} / {device_label}"
        self.audio_capture_source_label.setText(f"取得元: {label or '未設定'}")

    def set_translation_runtime_host(self, host: str | None) -> None:
        self.translation_runtime_host.setText(self._format_translation_runtime_host(host))

    def show_running_state(self, is_running: bool) -> None:
        self.start_button.setEnabled(not is_running)
        self.stop_button.setEnabled(is_running)
        self.retry_translation_button.setEnabled(is_running)
        self.audio_record_test_button.setEnabled(True)
        self.audio_output_test_button.setEnabled(True)
        self.open_setup_button.setEnabled(True)

    def set_history_entries(self, entries: list[SubtitleEntry]) -> None:
        self.history_view.clear()
        for entry in entries:
            self.history_view.appendPlainText(self._format_history_entry(entry))

    def append_history_entry(self, entry: SubtitleEntry) -> None:
        self.history_view.appendPlainText(self._format_history_entry(entry))
        scrollbar = self.history_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def refresh_diagnostics(self) -> None:
        lines: list[str] = []
        log_path = self._root_dir / "logs" / "app.log"
        lines.append(f"更新時刻: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"ログ: {log_path}")
        if log_path.exists():
            try:
                log_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                summary = self._build_log_summary(log_lines)
                if summary:
                    lines.append("要約:")
                    lines.extend(f"  {line}" for line in summary)
                recent = log_lines[-8:]
                if recent:
                    lines.append("最新ログ:")
                    lines.extend(f"  {line}" for line in recent)
                if not log_lines:
                    lines.append("ログはまだありません。")
            except Exception as exc:
                lines.append(f"ログ読み込み失敗: {exc}")
        else:
            lines.append("ログファイルがまだ作成されていません。")
        self.diagnostics_view.setPlainText("\n".join(lines))
        scrollbar = self.diagnostics_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def build_diagnostics_snapshot(self) -> dict:
        log_path = self._root_dir / "logs" / "app.log"
        summary_lines: list[str] = []
        recent_lines: list[str] = []
        if log_path.exists():
            try:
                log_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                summary_lines = self._build_log_summary(log_lines)
                recent_lines = log_lines[-8:]
            except Exception as exc:
                recent_lines = [f"ログ読み込み失敗: {exc}"]
        dependency_state = self._build_dependency_snapshot()
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "log_path": str(log_path),
            "summary": summary_lines,
            "recent": recent_lines,
            "runtime_status": self.runtime_status.text(),
            "translation_host": self.translation_runtime_host.text(),
            "translation_target_language": self.translation_target_language.text().strip(),
            "environment": self._build_environment_info(),
            "dependencies": dependency_state,
        }

    def export_diagnostics_json(self) -> Path:
        diagnostics_dir = self._root_dir / "logs"
        diagnostics_dir.mkdir(parents=True, exist_ok=True)
        snapshot = self.build_diagnostics_snapshot()
        output_path = diagnostics_dir / f"diagnostics_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        output_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        return output_path

    def copy_diagnostics_text(self) -> str:
        snapshot = self.build_diagnostics_snapshot()
        lines = [
            f"生成時刻: {snapshot['generated_at']}",
            f"ログ: {snapshot['log_path']}",
            f"実行状態: {snapshot['runtime_status']}",
        ]
        translation_host = snapshot.get("translation_host")
        if translation_host:
            lines.append(str(translation_host))
        translation_target_language = snapshot.get("translation_target_language")
        if translation_target_language:
            lines.append(f"翻訳先言語: {translation_target_language}")
        environment = snapshot.get("environment") or {}
        if environment:
            lines.append("起動環境:")
            lines.extend(f"- {key}: {value}" for key, value in environment.items())
        if snapshot["summary"]:
            lines.append("要約:")
            lines.extend(f"- {line}" for line in snapshot["summary"])
        if snapshot["recent"]:
            lines.append("最新ログ:")
            lines.extend(f"- {line}" for line in snapshot["recent"])
        return "\n".join(lines)

    def open_log_folder(self) -> None:
        log_dir = self._root_dir / "logs"
        try:
            os.startfile(log_dir)
            self.set_runtime_status(f"ログフォルダを開きました: {log_dir}")
        except Exception as exc:
            self.set_runtime_status(f"ログフォルダを開けませんでした: {exc}")

    @staticmethod
    def _build_log_summary(log_lines: list[str]) -> list[str]:
        keywords = ("ERROR", "WARNING", "Ollama", "translation", "Transcription", "setup", "起動", "復旧", "接続")
        picked: list[str] = []
        for line in reversed(log_lines):
            if any(keyword in line for keyword in keywords):
                picked.append(line)
            if len(picked) >= 6:
                break
        picked.reverse()
        return picked

    def _build_environment_info(self) -> dict[str, str]:
        return {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor() or "unknown",
            "hostname": socket.gethostname(),
            "cwd": str(Path.cwd()),
            "root_dir": str(self._root_dir),
            "frozen": str(bool(getattr(sys, "frozen", False))),
        }

    def _build_dependency_snapshot(self) -> list[dict[str, str]]:
        settings = self._current_settings
        items: list[dict[str, str]] = []
        items.append(
            {
                "key": "audio_channels",
                "title": "音声チャンネル数",
                "status": "OK",
                "detail": str(settings.audio.channels),
            }
        )
        items.append(
            {
                "key": "audio_output_device",
                "title": "音声出力デバイス",
                "status": "OK" if settings.audio.output_device_id else "NG",
                "detail": settings.audio.output_device_id or "未設定",
            }
        )
        items.append(
            {
                "key": "audio_capture_mode",
                "title": "音声取得モード",
                "status": "OK" if settings.audio.capture_source_mode else "NG",
                "detail": settings.audio.capture_source_mode or "未設定",
            }
        )
        items.append(
            {
                "key": "audio_capture_device",
                "title": "音声取得デバイス",
                "status": "OK" if settings.audio.capture_device_id else "NG",
                "detail": settings.audio.capture_device_id or "未設定",
            }
        )
        items.append(
            {
                "key": "whisper_executable",
                "title": "whisper.cpp 実行ファイル",
                "status": "OK" if settings.transcription.executable_path else "NG",
                "detail": settings.transcription.executable_path or "未設定",
            }
        )
        items.append(
            {
                "key": "whisper_release",
                "title": "whisper.cpp 版",
                "status": "OK" if settings.transcription.executable_path else "NG",
                "detail": _describe_whisper_executable(settings.transcription.executable_path),
            }
        )
        items.append(
            {
                "key": "whisper_model",
                "title": "Whisper モデル",
                "status": "OK" if settings.transcription.model_path else "NG",
                "detail": settings.transcription.model_path or "未設定",
            }
        )
        items.append(
            {
                "key": "ollama_host",
                "title": "Ollama 接続先",
                "status": "OK" if settings.translation.enabled else "NG",
                "detail": settings.translation.host,
            }
        )
        items.append(
            {
                "key": "translation_target_language",
                "title": "翻訳先言語",
                "status": "OK" if settings.translation.target_language else "NG",
                "detail": settings.translation.target_language or "未設定",
            }
        )
        items.append(
            {
                "key": "translation_model",
                "title": "翻訳モデル",
                "status": "OK" if settings.translation.model else "NG",
                "detail": settings.translation.model or "未設定",
            }
        )
        items.append(
            {
                "key": "logging",
                "title": "保存設定",
                "status": "OK" if settings.logging.enabled else "NG",
                "detail": f"history={settings.logging.save_history}, srt={settings.logging.save_srt}",
            }
        )
        return items

    def _emit_settings(self) -> None:
        if self._building:
            return
        self.whisper_version_label.setText(
            f"whisper.cpp 版: {_describe_whisper_executable(self.transcription_executable_path.text().strip())}"
        )
        self._current_settings.audio = self._collect_audio_settings()
        self._current_settings.transcription = self._collect_transcription_settings()
        self._current_settings.translation = self._collect_translation_settings()
        self._current_settings.logging = self._collect_logging_settings()
        self._current_settings.overlay = self._collect_overlay_settings()
        self.settings_changed.emit(self._current_settings)

    def _collect_audio_settings(self) -> AudioSettings:
        return AudioSettings(
            sample_rate=self.sample_rate.value(),
            channels=self.channels.value(),
            chunk_seconds=self.chunk_seconds.value(),
            capture_source_mode=self.audio_capture_mode.currentData() or "loopback",
            capture_device_id=self.audio_capture_device.currentData() or "",
            output_device_id=self.audio_output_device.currentData() or "",
        )

    def _collect_transcription_settings(self) -> TranscriptionSettings:
        return TranscriptionSettings(
            engine="whisper_cpp",
            model=self.transcription_model.text().strip() or DEFAULT_TRANSCRIPTION_MODEL,
            language=self.transcription_language.text().strip() or "en",
            executable_path=self.transcription_executable_path.text().strip(),
            model_path=self.transcription_model_path.text().strip(),
            enabled=self.transcription_enabled.isChecked(),
            beam_size=self.transcription_beam_size.value(),
            aggressive_filter=self.transcription_aggressive_filter.isChecked(),
        )

    def _collect_translation_settings(self) -> TranslationSettings:
        return TranslationSettings(
            engine="ollama",
            model=self.translation_model.text().strip(),
            temperature=self.translation_temperature.value(),
            enabled=self.translation_enabled.isChecked(),
            host=self.translation_host.text().strip() or DEFAULT_OLLAMA_HOST,
            target_language=self.translation_target_language.text().strip() or DEFAULT_TRANSLATION_TARGET_LANGUAGE,
        )

    def _collect_logging_settings(self) -> LoggingSettings:
        return LoggingSettings(
            enabled=self.logging_enabled.isChecked(),
            save_history=self.logging_save_history.isChecked(),
            save_srt=self.logging_save_srt.isChecked(),
        )

    def _collect_overlay_settings(self) -> OverlaySettings:
        return OverlaySettings(
            show_overlay=self.show_overlay.isChecked(),
            show_english=self.show_english.isChecked(),
            show_japanese=self.show_japanese.isChecked(),
            font_size_english=self.font_size_english.value(),
            font_size_japanese=self.font_size_japanese.value(),
            font_family_english=self.font_family_english.text().strip() or "Segoe UI",
            font_family_japanese=self.font_family_japanese.text().strip() or "Yu Gothic UI",
            text_color_english=self.text_color_english.text().strip() or "#FFFFFF",
            text_color_japanese=self.text_color_japanese.text().strip() or "#FFF2A8",
            background_color=self.background_color.text().strip() or "#000000",
            background_opacity=self.background_opacity.value(),
            width=self.overlay_width.value(),
            max_lines=self.max_lines.value(),
            line_spacing=self.line_spacing.value(),
            position_x=self.position_x.value(),
            position_y=self.position_y.value(),
            click_through=self.click_through.isChecked(),
            always_on_top=self.always_on_top.isChecked(),
        )

    def _apply_selected_model_preset(self) -> None:
        if self._building:
            return
        selected_path = self.transcription_model_preset.currentData()
        if not selected_path:
            self._emit_settings()
            return
        path = Path(selected_path)
        model_name = path.stem.removeprefix("ggml-")
        self.transcription_model.setText(model_name)
        self.transcription_model_path.setText(str(path))
        self._emit_settings()

    def _apply_selected_translation_model(self) -> None:
        if self._building:
            return
        selected_model = self.translation_model_preset.currentData()
        if not selected_model:
            self._emit_settings()
            return
        self.translation_model.setText(str(selected_model))
        self._emit_settings()

    def _apply_selected_transcription_workflow(self) -> None:
        if self._building:
            return
        preset = self.transcription_workflow_preset.currentData()
        if not preset:
            self._emit_settings()
            return
        self._building = True
        self._apply_transcription_workflow_preset(str(preset))
        self._building = False
        self._emit_settings()

    def _apply_transcription_workflow_preset(self, preset_key: str) -> None:
        preset = self._transcription_profile_definition(preset_key)
        if preset is None:
            return
        self.transcription_enabled.setChecked(True)
        self.transcription_language.setText(preset["source_language"])
        self.translation_target_language.setText(preset["target_language"])
        self.translation_enabled.setChecked(preset["translation_enabled"])
        self.chunk_seconds.setValue(preset["chunk_seconds"])
        self.transcription_beam_size.setValue(preset["beam_size"])
        self.transcription_aggressive_filter.setChecked(preset["aggressive_filter"])
        self.show_english.setChecked(True)
        self.show_japanese.setChecked(preset["show_japanese"])
        self._apply_recommended_model_by_name(self._recommended_model_name_for_mode(preset["mode"]))
        self.transcription_workflow_preset.setCurrentIndex(self._preset_index_for_key(preset_key))

    def _select_transcription_workflow_preset(
        self,
        source_language: str,
        model_name: str,
        beam_size: int,
        aggressive_filter: bool,
        translation_enabled: bool,
        translation_target_language: str,
        chunk_seconds: float,
    ) -> None:
        key = self._transcription_profile_key_for_settings(
            source_language=source_language,
            model_name=model_name,
            beam_size=beam_size,
            aggressive_filter=aggressive_filter,
            translation_enabled=translation_enabled,
            translation_target_language=translation_target_language,
            chunk_seconds=chunk_seconds,
        )
        self.transcription_workflow_preset.setCurrentIndex(self._preset_index_for_key(key))

    @staticmethod
    def _preset_index_for_key_in_combo(combo: QComboBox, key: str) -> int:
        index = 0
        for candidate_index in range(combo.count()):
            data = combo.itemData(candidate_index)
            if data == key:
                index = candidate_index
                break
        return index

    def _refresh_audio_output_devices(self) -> None:
        current_device_id = self.audio_output_device.currentData() if hasattr(self, "audio_output_device") else ""
        previous_building = self._building
        self._building = True
        self.audio_output_device.blockSignals(True)
        self.audio_output_device.clear()
        self.audio_output_device.addItem("既定の再生デバイス", "")
        for device in list_output_devices():
            label = device.name
            self.audio_output_device.addItem(label, device.device_id)
        index = 0
        if current_device_id:
            for candidate_index in range(self.audio_output_device.count()):
                if self.audio_output_device.itemData(candidate_index) == current_device_id:
                    index = candidate_index
                    break
        self.audio_output_device.setCurrentIndex(index)
        self.audio_output_device.blockSignals(False)
        self._building = previous_building
        if not previous_building and hasattr(self, "transcription_model"):
            self._emit_settings()

    def _refresh_audio_capture_devices(self) -> None:
        capture_mode = self.audio_capture_mode.currentData() if hasattr(self, "audio_capture_mode") else "loopback"
        current_device_id = self.audio_capture_device.currentData() if hasattr(self, "audio_capture_device") else ""
        previous_building = self._building
        self._building = True
        self.audio_capture_device.blockSignals(True)
        self.audio_capture_device.clear()
        self.audio_capture_device.addItem(default_capture_device_name(str(capture_mode or "loopback")), "")
        for device in list_capture_devices(str(capture_mode or "loopback")):
            self.audio_capture_device.addItem(device.name, device.device_id)
        index = 0
        if current_device_id:
            for candidate_index in range(self.audio_capture_device.count()):
                if self.audio_capture_device.itemData(candidate_index) == current_device_id:
                    index = candidate_index
                    break
        self.audio_capture_device.setCurrentIndex(index)
        self.audio_capture_device.blockSignals(False)
        self._building = previous_building
        if not previous_building and hasattr(self, "transcription_model"):
            self._emit_settings()

    def _select_audio_capture_mode(self, mode: str) -> None:
        normalized = (mode or "loopback").strip().lower()
        index = 0
        for candidate_index in range(self.audio_capture_mode.count()):
            if self.audio_capture_mode.itemData(candidate_index) == normalized:
                index = candidate_index
                break
        self.audio_capture_mode.setCurrentIndex(index)
        self._sync_audio_capture_source_label()

    def _select_audio_capture_device(self, device_id: str) -> None:
        index = 0
        for candidate_index in range(self.audio_capture_device.count()):
            if self.audio_capture_device.itemData(candidate_index) == device_id:
                index = candidate_index
                break
        self.audio_capture_device.setCurrentIndex(index)
        self._sync_audio_capture_source_label()

    def _select_audio_output_device(self, device_id: str) -> None:
        index = 0
        for candidate_index in range(self.audio_output_device.count()):
            if self.audio_output_device.itemData(candidate_index) == device_id:
                index = candidate_index
                break
        self.audio_output_device.setCurrentIndex(index)

    @staticmethod
    def _transcription_profile_definitions() -> list[dict[str, object]]:
        return [
            {
                "key": "light_ja_en",
                "label": "軽量 / 日本語音声 → 英訳",
                "mode": "light",
                "source_language": "ja",
                "target_language": "en",
                "translation_enabled": True,
                "chunk_seconds": 4.0,
                "beam_size": 1,
                "aggressive_filter": True,
                "show_japanese": True,
            },
            {
                "key": "balanced_ja_en",
                "label": "バランス / 日本語音声 → 英訳",
                "mode": "balanced",
                "source_language": "ja",
                "target_language": "en",
                "translation_enabled": True,
                "chunk_seconds": 3.0,
                "beam_size": 3,
                "aggressive_filter": False,
                "show_japanese": True,
            },
            {
                "key": "accuracy_ja_en",
                "label": "精度重視 / 日本語音声 → 英訳",
                "mode": "accuracy",
                "source_language": "ja",
                "target_language": "en",
                "translation_enabled": True,
                "chunk_seconds": 4.0,
                "beam_size": 5,
                "aggressive_filter": False,
                "show_japanese": True,
            },
            {
                "key": "light_ja_ja",
                "label": "軽量 / 日本語音声 → 日本語字幕",
                "mode": "light",
                "source_language": "ja",
                "target_language": "ja",
                "translation_enabled": False,
                "chunk_seconds": 4.0,
                "beam_size": 1,
                "aggressive_filter": True,
                "show_japanese": False,
            },
            {
                "key": "balanced_ja_ja",
                "label": "バランス / 日本語音声 → 日本語字幕",
                "mode": "balanced",
                "source_language": "ja",
                "target_language": "ja",
                "translation_enabled": False,
                "chunk_seconds": 3.0,
                "beam_size": 3,
                "aggressive_filter": False,
                "show_japanese": False,
            },
            {
                "key": "accuracy_ja_ja",
                "label": "精度重視 / 日本語音声 → 日本語字幕",
                "mode": "accuracy",
                "source_language": "ja",
                "target_language": "ja",
                "translation_enabled": False,
                "chunk_seconds": 4.0,
                "beam_size": 5,
                "aggressive_filter": False,
                "show_japanese": False,
            },
            {
                "key": "light_en_ja",
                "label": "軽量 / 英語音声 → 和訳",
                "mode": "light",
                "source_language": "en",
                "target_language": "ja",
                "translation_enabled": True,
                "chunk_seconds": 4.0,
                "beam_size": 1,
                "aggressive_filter": True,
                "show_japanese": True,
            },
            {
                "key": "balanced_en_ja",
                "label": "バランス / 英語音声 → 和訳",
                "mode": "balanced",
                "source_language": "en",
                "target_language": "ja",
                "translation_enabled": True,
                "chunk_seconds": 3.0,
                "beam_size": 3,
                "aggressive_filter": False,
                "show_japanese": True,
            },
            {
                "key": "accuracy_en_ja",
                "label": "精度重視 / 英語音声 → 和訳",
                "mode": "accuracy",
                "source_language": "en",
                "target_language": "ja",
                "translation_enabled": True,
                "chunk_seconds": 4.0,
                "beam_size": 5,
                "aggressive_filter": False,
                "show_japanese": True,
            },
        ]

    def _transcription_profile_definition(self, preset_key: str) -> dict[str, object] | None:
        for preset in self._transcription_profile_definitions():
            if preset["key"] == preset_key:
                return preset
        return None

    def _transcription_profile_key_for_settings(
        self,
        *,
        source_language: str,
        model_name: str,
        beam_size: int,
        aggressive_filter: bool,
        translation_enabled: bool,
        translation_target_language: str,
        chunk_seconds: float,
    ) -> str:
        normalized_model = (model_name or "").strip().lower()
        normalized_language = (source_language or "").strip().lower()
        normalized_target = (translation_target_language or "").strip().lower()
        normalized_chunk = round(float(chunk_seconds), 1)
        for preset in self._transcription_profile_definitions():
            if preset["source_language"] != normalized_language:
                continue
            if preset["target_language"] != normalized_target:
                continue
            if preset["translation_enabled"] != translation_enabled:
                continue
            if preset["beam_size"] != beam_size:
                continue
            if preset["aggressive_filter"] != aggressive_filter:
                continue
            if round(float(preset["chunk_seconds"]), 1) != normalized_chunk:
                continue
            preferred_models = self._recommended_models_for_mode(str(preset["mode"]))
            if normalized_model and normalized_model not in preferred_models:
                continue
            return str(preset["key"])
        return ""

    def _recommended_models_for_mode(self, mode: str) -> list[str]:
        if mode == "light":
            return ["small", "medium"]
        if mode == "balanced":
            return ["medium", "small"]
        if mode == "accuracy":
            return ["large-v3", "medium", "small"]
        return ["medium", "small", "large-v3"]

    def _recommended_model_name_for_mode(self, mode: str) -> str:
        for model_name in self._recommended_models_for_mode(mode):
            if self._find_recommended_model_path(model_name) is not None:
                return model_name
        return self._recommended_models_for_mode(mode)[0]

    @staticmethod
    def _format_translation_runtime_host(host: str | None) -> str:
        if not host:
            return "翻訳先: 無効"
        return f"翻訳先: {host}"

    def _apply_recommended_model_by_name(self, model_name: str) -> None:
        self.transcription_model.setText(model_name)
        preferred_path = self._find_recommended_model_path(model_name)
        if preferred_path is None:
            self.transcription_model_path.setText("")
            self._select_model_preset("")
            return
        self.transcription_model_path.setText(str(preferred_path))
        self._select_model_preset(str(preferred_path))

    def _find_recommended_model_path(self, model_name: str) -> Path | None:
        return self._resolve_whisper_model_path(f"ggml-{model_name}.bin")

    def _resolve_whisper_model_path(self, file_name: str) -> Path | None:
        candidate_dirs = _whisper_model_dirs(self._root_dir)
        for base_dir in candidate_dirs:
            candidate = base_dir / file_name
            if candidate.exists():
                return candidate
        return None

    def _select_model_preset(self, model_path: str) -> None:
        normalized = str(Path(model_path)) if model_path else ""
        index = 0
        for candidate_index in range(1, self.transcription_model_preset.count()):
            data = self.transcription_model_preset.itemData(candidate_index)
            if data and str(Path(data)) == normalized:
                index = candidate_index
                break
        self.transcription_model_preset.setCurrentIndex(index)

    def _select_translation_model_preset(self, model_name: str) -> None:
        index = 0
        for candidate_index in range(1, self.translation_model_preset.count()):
            data = self.translation_model_preset.itemData(candidate_index)
            if data == model_name:
                index = candidate_index
                break
        self.translation_model_preset.setCurrentIndex(index)

    def _preset_index_for_key(self, key: str) -> int:
        index = 0
        for candidate_index in range(1, self.transcription_workflow_preset.count()):
            data = self.transcription_workflow_preset.itemData(candidate_index)
            if data == key:
                index = candidate_index
                break
        return index

    def apply_recommended_language_profile(self, source_language: str, target_language: str, model_name: str) -> None:
        if self._building:
            return
        self._building = True
        self.transcription_language.setText(source_language)
        self.translation_target_language.setText(target_language)
        self._apply_recommended_model_by_name(model_name)
        self._building = False
        self._emit_settings()

    def _discover_model_candidates(self) -> list[tuple[str, str]]:
        candidates: list[tuple[str, str]] = []
        seen: set[str] = set()
        for models_dir in _whisper_model_dirs(self._root_dir):
            if not models_dir.exists():
                continue
            for path in sorted(models_dir.glob("ggml-*.bin")):
                if path.name.startswith("for-tests-"):
                    continue
                resolved = str(path.resolve()).lower()
                if resolved in seen:
                    continue
                seen.add(resolved)
                label = path.stem.removeprefix("ggml-")
                candidates.append((label, str(path)))
        return candidates

    def _discover_translation_model_candidates(self) -> list[tuple[str, str]]:
        manifest_path = self._root_dir / "config" / "dependency_manifest.json"
        fallback = [
            ("translategemma:4b | 翻訳専用 / 軽量", "translategemma:4b"),
            ("llama3.2:3b | 多言語翻訳 / 軽量", "llama3.2:3b"),
            ("qwen2.5:7b | 多言語翻訳 / 中量", "qwen2.5:7b"),
        ]
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return fallback

        entries = manifest.get("ollama_models", [])
        candidates: list[tuple[str, str]] = []
        for item in entries:
            model_id = str(item.get("id", "")).strip()
            label = str(item.get("label", "")).strip()
            if not model_id:
                continue
            candidates.append((label or model_id, model_id))
        return candidates or fallback

    def _connect_change(self, control) -> None:
        if hasattr(control, "valueChanged"):
            control.valueChanged.connect(lambda *_: self._emit_settings())
        elif hasattr(control, "textChanged"):
            control.textChanged.connect(lambda *_: self._emit_settings())
        elif hasattr(control, "stateChanged"):
            control.stateChanged.connect(lambda *_: self._emit_settings())

    @staticmethod
    def _format_history_entry(entry: SubtitleEntry) -> str:
        start = "--:--"
        end = "--:--"
        if entry.start_time is not None:
            minutes, seconds = divmod(int(entry.start_time), 60)
            start = f"{minutes:02}:{seconds:02}"
        if entry.end_time is not None:
            minutes, seconds = divmod(int(entry.end_time), 60)
            end = f"{minutes:02}:{seconds:02}"
        source = entry.source_text or ""
        translated = entry.translated_text or ""
        return f"[{start} - {end}] {source}\n{translated}\n"

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


class AdvancedSettingsDialog(QDialog):
    def __init__(self, settings_window: SettingsWindow, parent=None) -> None:
        super().__init__(parent or settings_window)
        self._settings_window = settings_window
        self.setWindowTitle("詳細設定")
        self.resize(1100, 980)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(QLabel("ここでは見た目、保存、診断をまとめて調整できます。"))
        layout.addWidget(self._settings_window._overlay_group)
        layout.addWidget(self._settings_window._logging_group)
        layout.addWidget(self._settings_window._diagnostics_group)
        layout.addWidget(self._settings_window._history_group)
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        outer = QVBoxLayout(self)
        outer.addWidget(scroll)
        outer.addWidget(buttons)



