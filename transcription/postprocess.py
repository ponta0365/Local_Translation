from __future__ import annotations

import re
from difflib import SequenceMatcher


_SHORT_FILLERS = {
    "ah",
    "aha",
    "eh",
    "er",
    "ha",
    "hey",
    "hmm",
    "huh",
    "mm",
    "mhm",
    "oh",
    "oops",
    "ow",
    "uh",
    "uhh",
    "uhm",
    "um",
    "umm",
    "wow",
    "yo",
    "yup",
    "yeah",
    "yes",
    "no",
    "nope",
    "okay",
    "ok",
    "alright",
    "right",
    "bye",
    "hello",
    "hi",
}

_SOUND_ONLY_PATTERNS = (
    re.compile(r"^\(([^)]+)\)$"),
    re.compile(r"^\*([^*]+)\*$"),
)


class PostProcessor:
    def __init__(self, aggressive_filter: bool = False) -> None:
        self._last_text = ""
        self._aggressive_filter = aggressive_filter

    def normalize(self, text: str) -> str:
        cleaned = re.sub(r"\s+", " ", text or "").strip()
        cleaned = cleaned.replace(" [BLANK_AUDIO]", "").replace("[BLANK_AUDIO]", "").strip()
        cleaned = cleaned.strip("- ")
        return cleaned

    def should_emit(self, text: str) -> bool:
        if not text:
            return False
        if self._is_basic_short_noise(text):
            return False
        if self._aggressive_filter:
            if self._is_short_noise(text):
                return False
            if self._is_sound_only(text):
                return False
            if self._is_repetitive_fragment(text):
                return False
        if text == self._last_text:
            return False
        similarity = SequenceMatcher(None, self._last_text, text).ratio() if self._last_text else 0.0
        if similarity >= 0.92:
            return False
        self._last_text = text
        return True

    def reset(self) -> None:
        self._last_text = ""

    def _is_basic_short_noise(self, text: str) -> bool:
        return len(text) <= 2 and text.isalpha()

    def _is_short_noise(self, text: str) -> bool:
        lowered = text.lower().strip(".!?,")
        words = [word for word in re.findall(r"[a-z']+", lowered) if word]
        if not words:
            return len(text) < 4
        if len(words) == 1 and (len(words[0]) <= 2 or words[0] in _SHORT_FILLERS):
            return True
        if len(words) == 2 and all(word in _SHORT_FILLERS for word in words):
            return True
        return False

    def _is_sound_only(self, text: str) -> bool:
        lowered = text.lower().strip()
        for pattern in _SOUND_ONLY_PATTERNS:
            match = pattern.match(lowered)
            if match:
                inner = match.group(1)
                if any(token in inner for token in ("music", "laugh", "applause", "clap", "sigh", "gasps", "gasp", "cheer", "babbling", "speaking foreign language", "soft music", "upbeat music")):
                    return True
        return False

    def _is_repetitive_fragment(self, text: str) -> bool:
        words = [word for word in re.findall(r"[a-z']+", text.lower()) if word]
        if len(words) < 3:
            return False
        unique = set(words)
        if len(unique) == 1:
            return True
        if len(unique) == 2 and len(words) >= 4:
            most_common_ratio = max(words.count(word) for word in unique) / len(words)
            if most_common_ratio >= 0.75:
                return True
        return False
