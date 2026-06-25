# Local Translation Overlay

Windows 11 向けのローカル字幕オーバーレイアプリです。現在は、`PyAudioWPatch` を使った WASAPI loopback / マイク音声取得、`whisper.cpp` による多言語文字起こし、Ollama による任意言語翻訳、字幕履歴表示、JSONL / SRT 保存に加えて、初回セットアップ画面から重い依存を外部取得できます。

開発・実行の前提は、同梱の PC コンテキスト `pc_context_for_vibe_coding_20260618.json` を参照してください。現在の既定は Python 3.12 系、AMD GPU、D: / H: への大容量データ配置です。

## Requirements

- Python 3.12
- Windows 11
- Ollama
- ネットワーク接続（初回セットアップ時の依存取得用）
- 依存の正本は `pyproject.toml`

## Install

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
py -3.12 -m pip install -e .
```

## Run

```powershell
.\scripts\Start-LocalTranslationOverlay.ps1
```

または、実行ポリシーを気にしたくない場合は `Start-LocalTranslationOverlay.cmd` を使えます。

## EXE Build

配布用 EXE は [LocalTranslationOverlay.exe](D:\AI\Local_Translation\dist\LocalTranslationOverlay\LocalTranslationOverlay.exe) に出力されます。

```powershell
.\scripts\Build-LocalTranslationOverlay.ps1
```

同様に `Build-LocalTranslationOverlay.cmd` でも起動できます。

## Current Capabilities

- 透明オーバーレイウィンドウ
- 2 段字幕表示
- 設定画面
- JSON 設定保存 / 復元
- `PyAudioWPatch` による WASAPI loopback / マイク音声取得
- whisper.cpp による多言語文字起こし
- Ollama による任意言語翻訳
- 重い依存を初回セットアップで取得
- 字幕履歴表示
- JSON Lines / SRT 保存
- 開始 / 停止の基本フロー

## First Setup

不足している依存がある場合、起動時にセットアップ画面が表示されます。

セットアップ画面でできること:

- 検出済みの `whisper-cli.exe` をそのまま使う
- `whisper.cpp` 実行ファイル ZIP のダウンロードと展開
- Whisper モデルのダウンロード
- Ollama モデルの `pull`
- 依存状態の再確認

注意:

- 既存の GPU 対応 `whisper-cli.exe` が見つかれば、それを優先して使えます
- リポジトリ同梱の `whisper.cpp/20260620/` は配布時にそのまま含められます
- 自動取得した `whisper.cpp` 実行ファイルはアプリ配下の `whisper.cpp/<package-id>/` に展開されます
- Ollama 本体が未導入なら、先にインストールしてください
- Whisper モデルはアプリ配下の `models/` に保存されます
- Ollama の接続先は、`11434` が競合した場合でも起動時に自動で空きポートへ切り替わります
- 切り替わった実行時ホストは設定画面に表示されます
- 言語プリセットから `日本語音声 → 英訳` と `英語音声 → 和訳` を切り替えられます

## Dependency Manifest

外部取得対象は [config/dependency_manifest.json](D:\AI\Local_Translation\config\dependency_manifest.json) で定義しています。
- 形式は [config/dependency_manifest.schema.json](D:\AI\Local_Translation\config\dependency_manifest.schema.json) で検証します。
- リンク切れ対策として、[config/dependency_manifest_ai_prompt.json](D:\AI\Local_Translation\config\dependency_manifest_ai_prompt.json) を AI に渡して最新のダウンロード先へ更新した manifest を再生成できます。
- 再生成した `dependency_manifest.json` は、そのまま差し替える前に内容を確認してください。

## License

- 本体コードは GPLv3 以降で配布します
- 第三者ライセンス一覧は [THIRD_PARTY_NOTICES.md](/D:/AI/Local_Translation/THIRD_PARTY_NOTICES.md) を参照してください
- 配布用 EXE にも `LICENSE` と `THIRD_PARTY_NOTICES.md` を同梱します

## Dependency Management

- `pyproject.toml` を正本にして runtime 依存を管理します
- `requirements.txt` は互換用のミラーとして残しています
- 起動は `.venv` を必ず経由する PowerShell スクリプトを使うと安定します

## Config Files

- `config/default_settings.json`
- `config/user_settings.json`
- `config/dependency_manifest.json`
- `whisper.cpp/20260620/` は更新版の同梱実行ファイル群です

## Saved Files

- JSON Lines 履歴: `logs/history/subtitle_history_YYYYMMDD_HHMMSS.jsonl`
- SRT: `logs/srt/subtitle_YYYYMMDD_HHMMSS.srt`

## Recommended Runtime Settings

- Whisper モデル: `small` は日本語向けの多言語モデル、`small.en-q5_1` は英語専用
- 文字起こし言語: `ja` にすると日本語字幕向け
- 翻訳モデル: `translategemma:4b`
- 翻訳先言語: `ja` で日本語、`en` で英訳
- チャンク秒数: `2.0`

日本語の音声を「日本語字幕 + 英訳字幕」で出したい場合は、言語プリセットの `日本語音声 → 英訳` を押すか、文字起こし言語を `ja`、Whisper モデルを `small` か `medium`、翻訳先言語を `en` に設定してください。

## Future Work

1. Ollama 本体の導入案内強化
2. セットアップ画面から保存先変更
3. ホットキーや起動オプションの追加
