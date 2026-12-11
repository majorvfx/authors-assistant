"""Paragraph-aware PDF reading for the editor.

The audiobook converter reads each PDF page as one block of text. The editor
works paragraph by paragraph (an edit re-records only its paragraph), so here
each page is split into PyMuPDF text blocks, which follow the paragraphs as
they are laid out on the page.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Tuple

_PAGE_NUMBER = re.compile(r"^\s*(?:page\s+)?[-–—]?\s*\d{1,4}\s*[-–—]?\s*$", re.IGNORECASE)
_SOFT_HYPHEN = re.compile(r"(\w)-\n(\w)")


def _block_text(raw: str) -> str:
    text = raw.replace("­", "")
    text = _SOFT_HYPHEN.sub(r"\1\2", text)  # re-join words broken across lines
    text = re.sub(r"\s*\n\s*", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def pdf_page_paragraphs(path: Path) -> List[Tuple[int, List[str]]]:
    """Return (page number, paragraphs) for each page that has text."""
    import fitz  # PyMuPDF, already used by the converter

    pages: List[Tuple[int, List[str]]] = []
    with fitz.open(str(path)) as document:
        for index, page in enumerate(document):
            paragraphs: List[str] = []
            for block in page.get_text("blocks", sort=True):
                if len(block) >= 7 and block[6] != 0:
                    continue  # image block
                text = _block_text(block[4])
                if not text or _PAGE_NUMBER.match(text):
                    continue
                paragraphs.append(text)
            if paragraphs:
                pages.append((index + 1, paragraphs))
    return pages


def apply_pdf_paragraphs(extraction, path: Path) -> None:
    """Replace an extraction's page texts with paragraph-split ones."""
    from abogen.text_extractor import ExtractedChapter

    try:
        pages = pdf_page_paragraphs(path)
    except Exception:  # keep the converter's reading if anything goes wrong
        return
    if pages:
        extraction.chapters = [
            ExtractedChapter(title=f"Page {number}", text="\n\n".join(paragraphs))
            for number, paragraphs in pages
        ]
