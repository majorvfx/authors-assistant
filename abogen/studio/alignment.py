"""Match engine word timings to character positions in the paragraph text.

The editor highlights words by character range, while the TTS engine reports
words with times. These helpers line the two up. When an engine gives no
word timings (non-English Kokoro, Supertonic), timings are spread over the
words in proportion to their length, which is approximate but still lets the
editor follow along.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, List, Optional, Sequence, Tuple

from .models import WordTiming

_WORD_RE = re.compile(r"\S+")
_HAS_ALNUM = re.compile(r"\w", re.UNICODE)

# How far ahead (in characters) to look for the next token before giving up.
_SEARCH_WINDOW = 200


def _fold(text: str) -> str:
    """Lowercase and fold typographic quotes/dashes so matching is lenient."""
    text = unicodedata.normalize("NFKC", text).lower()
    return (
        text.replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("—", "-")
        .replace("–", "-")
    )


def align_tokens(
    paragraph_text: str,
    tokens: Iterable[Tuple[str, Optional[float], Optional[float]]],
) -> List[WordTiming]:
    """Align (text, start, end) tokens to ``paragraph_text``.

    Punctuation-only tokens are dropped. Tokens whose text can't be found
    near the current position keep their timing but get char offsets of -1.
    """
    folded = _fold(paragraph_text)
    # NFKC can change length for some characters; fall back to a plain
    # lowercase copy when it does so offsets stay valid.
    if len(folded) != len(paragraph_text):
        folded = paragraph_text.lower()

    words: List[WordTiming] = []
    cursor = 0
    for raw_text, start, end in tokens:
        text = (raw_text or "").strip()
        if not text or not _HAS_ALNUM.search(text):
            continue
        start_f = float(start) if start is not None else None
        end_f = float(end) if end is not None else None
        needle = _fold(text)
        index = folded.find(needle, cursor, cursor + _SEARCH_WINDOW + len(needle))
        if index >= 0:
            char_start, char_end = index, index + len(needle)
            cursor = char_end
        else:
            char_start = char_end = -1
        words.append(
            WordTiming(
                text=text,
                start=start_f if start_f is not None else -1.0,
                end=end_f if end_f is not None else -1.0,
                char_start=char_start,
                char_end=char_end,
            )
        )
    _fill_missing_times(words)
    return words


def _fill_missing_times(words: List[WordTiming]) -> None:
    """Give tokens without timestamps the end time of the previous word."""
    previous_end = 0.0
    for word in words:
        if word.start < 0:
            word.start = previous_end
        if word.end < word.start:
            word.end = word.start
        previous_end = word.end


def proportional_timings(
    paragraph_text: str, duration: float, lead_in: float = 0.0
) -> List[WordTiming]:
    """Spread ``duration`` over the words of the text by character length."""
    matches = [m for m in _WORD_RE.finditer(paragraph_text)]
    if not matches or duration <= 0:
        return []
    span = max(duration - lead_in, 0.0)
    weights = [len(m.group(0)) + 1 for m in matches]
    total = float(sum(weights))
    words: List[WordTiming] = []
    elapsed = lead_in
    for match, weight in zip(matches, weights):
        length = span * weight / total
        words.append(
            WordTiming(
                text=match.group(0),
                start=round(elapsed, 4),
                end=round(elapsed + length, 4),
                char_start=match.start(),
                char_end=match.end(),
            )
        )
        elapsed += length
    return words


def shift_timings(words: Sequence[WordTiming], offset: float) -> List[WordTiming]:
    return [
        WordTiming(
            text=w.text,
            start=w.start + offset,
            end=w.end + offset,
            char_start=w.char_start,
            char_end=w.char_end,
        )
        for w in words
    ]
