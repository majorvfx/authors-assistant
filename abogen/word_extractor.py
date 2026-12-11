"""Text extraction for Microsoft Word documents (.docx and legacy .doc).

.docx files are read directly with python-docx. Chapters come from heading
styles (Title / Heading 1, or Heading 2 when a document has no Heading 1).
Documents without headings are split into pages using explicit page breaks
and, failing that, the page breaks Word recorded the last time it laid the
document out (``w:lastRenderedPageBreak``), so users can pick a page range.

Legacy .doc files are converted to .docx with LibreOffice (``soffice``) when
it is installed. Google Docs users can export with File > Download > .docx.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"

# Marker used internally while walking a paragraph's runs.
_PAGE_BREAK = "\f"
_RENDERED_BREAK = "\v"

_HEADING_RE = re.compile(r"^heading\s*(\d+)$", re.IGNORECASE)

DOC_CONVERSION_HINT = (
    "Legacy .doc files need LibreOffice to convert them. Install LibreOffice "
    "(https://www.libreoffice.org) or open the file in Word or Google Docs and "
    "save it as .docx."
)


@dataclass
class _Block:
    text: str
    heading_level: Optional[int] = None  # 0 = Title, 1 = Heading 1, ...
    page_break_before: bool = False
    rendered_break_before: bool = False


@dataclass
class WordDocument:
    blocks: List[_Block] = field(default_factory=list)
    title: Optional[str] = None
    author: Optional[str] = None
    subject: Optional[str] = None
    keywords: Optional[str] = None
    language: Optional[str] = None
    year: Optional[str] = None


def _heading_level(style_name: str) -> Optional[int]:
    name = (style_name or "").strip()
    if not name:
        return None
    if name.lower() == "title":
        return 0
    match = _HEADING_RE.match(name)
    if match:
        return int(match.group(1))
    return None


def _paragraph_pieces(p_element) -> List[str]:
    """Return text pieces of a paragraph, with break markers as separate items."""
    pieces: List[str] = []
    buffer: List[str] = []

    def flush() -> None:
        if buffer:
            pieces.append("".join(buffer))
            buffer.clear()

    for node in p_element.iter():
        tag = node.tag
        if tag == f"{_W}t":
            buffer.append(node.text or "")
        elif tag == f"{_W}tab":
            buffer.append(" ")
        elif tag in (f"{_W}cr",):
            buffer.append("\n")
        elif tag == f"{_W}br":
            if node.get(f"{_W}type") == "page":
                flush()
                pieces.append(_PAGE_BREAK)
            else:
                buffer.append("\n")
        elif tag == f"{_W}lastRenderedPageBreak":
            flush()
            pieces.append(_RENDERED_BREAK)
        elif tag == f"{_W}noBreakHyphen":
            buffer.append("-")
    flush()
    return pieces


def _pieces_to_blocks(
    pieces: List[str],
    heading_level: Optional[int],
    page_break_before: bool,
    rendered_break_before: bool = False,
) -> Tuple[List[_Block], bool, bool]:
    """Turn paragraph pieces into blocks.

    Returns the blocks plus (page, rendered) break flags left over after the
    last text, which belong to the next paragraph.
    """
    blocks: List[_Block] = []
    pending_page = page_break_before
    pending_rendered = rendered_break_before
    current: List[str] = []

    def emit() -> None:
        nonlocal pending_page, pending_rendered
        text = "".join(current).strip()
        current.clear()
        if text:
            blocks.append(
                _Block(
                    text=text,
                    heading_level=heading_level,
                    page_break_before=pending_page,
                    rendered_break_before=pending_rendered,
                )
            )
            pending_page = False
            pending_rendered = False

    for piece in pieces:
        if piece == _PAGE_BREAK:
            emit()
            pending_page = True
        elif piece == _RENDERED_BREAK:
            emit()
            pending_rendered = True
        else:
            current.append(piece)
    emit()
    return blocks, pending_page, pending_rendered


def read_docx(path: Path) -> WordDocument:
    try:
        import docx  # type: ignore[import]
        from docx.table import Table  # type: ignore[import]
        from docx.text.paragraph import Paragraph  # type: ignore[import]
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ValueError(
            "Reading .docx files requires the 'python-docx' package."
        ) from exc

    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise ValueError(f"Could not open Word document {path.name}: {exc}") from exc

    result = WordDocument()
    props = document.core_properties
    result.title = (props.title or "").strip() or None
    result.author = (props.author or "").strip() or None
    result.subject = (props.subject or "").strip() or None
    result.keywords = (props.keywords or "").strip() or None
    result.language = (props.language or "").strip() or None
    created = props.created
    if created is not None:
        result.year = str(created.year)

    body = document.element.body
    carry_page = False
    carry_rendered = False
    for child in body.iterchildren():
        if child.tag == f"{_W}p":
            paragraph = Paragraph(child, document)
            try:
                style_name = paragraph.style.name if paragraph.style is not None else ""
            except Exception:
                style_name = ""
            level = _heading_level(style_name)
            ppr = child.find(f"{_W}pPr")
            page_break_before = False
            if ppr is not None:
                pbb = ppr.find(f"{_W}pageBreakBefore")
                if pbb is not None and pbb.get(f"{_W}val", "true") not in ("0", "false"):
                    page_break_before = True
            pieces = _paragraph_pieces(child)
            blocks, carry_page, carry_rendered = _pieces_to_blocks(
                pieces,
                level,
                page_break_before or carry_page,
                carry_rendered,
            )
            result.blocks.extend(blocks)
        elif child.tag == f"{_W}tbl":
            table = Table(child, document)
            for row in table.rows:
                cells: List[str] = []
                for cell in row.cells:
                    text = " ".join(
                        "".join(p for p in _paragraph_pieces(par._p) if p not in (_PAGE_BREAK, _RENDERED_BREAK)).strip()
                        for par in cell.paragraphs
                    ).strip()
                    if text and (not cells or cells[-1] != text):
                        cells.append(text)
                if cells:
                    result.blocks.append(
                        _Block(
                            text=" | ".join(cells),
                            page_break_before=carry_page,
                            rendered_break_before=carry_rendered,
                        )
                    )
                    carry_page = False
                    carry_rendered = False
    return result


def _join(blocks: List[_Block]) -> str:
    return "\n\n".join(block.text for block in blocks if block.text)


def split_into_sections(document: WordDocument, default_title: str) -> Tuple[List[Tuple[str, str]], str]:
    """Split a Word document into (title, text) sections.

    Returns the sections and a label: "chapters" when headings were used,
    otherwise "pages".
    """
    blocks = document.blocks
    levels = sorted({b.heading_level for b in blocks if b.heading_level is not None and b.text})
    if document.title is None:
        title_block = next((b for b in blocks if b.heading_level == 0 and b.text), None)
        if title_block is not None:
            document.title = title_block.text.strip()
    split_level: Optional[int] = None
    for candidate in (1, 2):
        if sum(1 for b in blocks if b.heading_level == candidate and b.text) >= 1:
            split_level = candidate
            break
    if split_level is None and levels:
        split_level = levels[0]

    sections: List[Tuple[str, str]] = []

    if split_level is not None:
        current_title = default_title
        current: List[_Block] = []
        for block in blocks:
            if block.text and block.heading_level == split_level:
                if _join(current).strip():
                    sections.append((current_title, _join(current)))
                current_title = block.text.strip()
                current = [block]
            else:
                current.append(block)
        if _join(current).strip():
            sections.append((current_title, _join(current)))
        if sections:
            return sections, "chapters"

    # No headings: split by explicit page breaks, else Word's rendered breaks.
    use_explicit = any(b.page_break_before for b in blocks)
    use_rendered = not use_explicit and any(b.rendered_break_before for b in blocks)
    if use_explicit or use_rendered:
        pages: List[List[_Block]] = [[]]
        for block in blocks:
            breaks = block.page_break_before if use_explicit else block.rendered_break_before
            if breaks and pages[-1]:
                pages.append([])
            pages[-1].append(block)
        page_number = 0
        for page in pages:
            page_number += 1
            text = _join(page)
            if text.strip():
                sections.append((f"Page {page_number}", text))
        if sections:
            return sections, "pages"

    text = _join(blocks)
    return [(document.title or default_title, text)], "pages"


def _find_soffice() -> Optional[str]:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None


def convert_doc_to_docx(path: Path, out_dir: Path) -> Path:
    """Convert a legacy .doc file to .docx with LibreOffice."""
    soffice = _find_soffice()
    if not soffice:
        raise ValueError(DOC_CONVERSION_HINT)
    with tempfile.TemporaryDirectory(prefix="abogen_lo_profile_") as profile_dir:
        profile_url = Path(profile_dir).resolve().as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_url}",
            "--headless",
            "--convert-to",
            "docx",
            "--outdir",
            str(out_dir),
            str(path),
        ]
        try:
            subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                timeout=180,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            raise ValueError(f"LibreOffice could not convert {path.name}: {exc}") from exc
    converted = out_dir / (path.stem + ".docx")
    if not converted.exists():
        raise ValueError(f"LibreOffice did not produce a .docx for {path.name}")
    return converted


def read_word_file(path: Path) -> WordDocument:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return read_docx(path)
    if suffix == ".doc":
        with tempfile.TemporaryDirectory(prefix="abogen_doc_") as tmp:
            converted = convert_doc_to_docx(path, Path(tmp))
            return read_docx(converted)
    raise ValueError(f"Not a Word document: {path.name}")
