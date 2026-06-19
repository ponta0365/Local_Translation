from __future__ import annotations

from dataclasses import dataclass

import requests

from app.state import TranslationSettings
from logs.logger import get_logger


PROMPT_TEMPLATE = """あなたはリアルタイム字幕翻訳器です。
入力された英語を、日本語の字幕として短く自然に訳してください。
条件:
- 説明を足さない
- 要約しすぎない
- 1から2行程度で読める長さを優先
- 固有名詞は保持
- 出力は翻訳文のみ

入力:
{english_text}
"""


@dataclass
class TranslationResult:
    english_text: str
    japanese_text: str
    start_time: float | None = None
    end_time: float | None = None


class OllamaClient:
    def __init__(self, settings: TranslationSettings) -> None:
        self._settings = settings
        self._logger = get_logger(__name__)
        self._session = requests.Session()

    def translate(self, english_text: str) -> TranslationResult:
        if not self._settings.model:
            raise ValueError("Ollama の翻訳モデルが設定されていません。")

        target_url = f"{self._settings.host.rstrip('/')}/api/generate"
        self._logger.info("POST %s model=%s", target_url, self._settings.model)
        response = self._session.post(
            target_url,
            json={
                "model": self._settings.model,
                "prompt": PROMPT_TEMPLATE.format(english_text=english_text),
                "stream": False,
                "options": {
                    "temperature": self._settings.temperature,
                },
            },
            timeout=(5, 20),
        )
        self._logger.info("Ollama response status=%s", response.status_code)
        response.raise_for_status()
        data = response.json()
        translated = (data.get("response") or "").strip()
        return TranslationResult(english_text=english_text, japanese_text=translated)

    def close(self) -> None:
        self._session.close()
