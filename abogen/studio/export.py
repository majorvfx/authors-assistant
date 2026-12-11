"""Export a studio project as audio (WAV, MP3, M4B, FLAC, Opus) or as a
document (.docx, Markdown, plain text)."""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .models import StudioProject
from .store import DEFAULT_PARAGRAPH_GAP, StudioStore

logger = logging.getLogger(__name__)

AUDIO_FORMATS: Dict[str, Dict[str, Any]] = {
    "mp3": {"mime": "audio/mpeg", "codec": ["-c:a", "libmp3lame", "-qscale:a", "2"]},
    "m4b": {
        "mime": "audio/mp4",
        "codec": ["-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart"],
    },
    "flac": {"mime": "audio/flac", "codec": ["-c:a", "flac"]},
    "opus": {"mime": "audio/ogg", "codec": ["-c:a", "libopus", "-b:a", "64k"]},
    "wav": {"mime": "audio/wav", "codec": None},
}

DOCUMENT_FORMATS: Dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}


class ExportError(RuntimeError):
    pass


def safe_stem(title: str) -> str:
    stem = re.sub(r"[^\w\- ]+", "", title or "").strip()
    stem = re.sub(r"\s+", " ", stem)
    return stem[:80] or "export"


def chapter_marks(
    store: StudioStore,
    project: StudioProject,
    section_ids: Optional[Iterable[str]] = None,
    gap: float = DEFAULT_PARAGRAPH_GAP,
    pages: Optional[tuple] = None,
) -> List[Dict[str, Any]]:
    """Start/end times of each section in the exported audio."""
    timeline = store.timeline(project, section_ids, gap, pages)
    by_section: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for entry in timeline["paragraphs"]:
        if entry["start"] is None:
            continue
        sid = entry["section_id"]
        if sid not in by_section:
            by_section[sid] = {"start": entry["start"], "end": entry["end"]}
            order.append(sid)
        by_section[sid]["end"] = entry["end"]
    marks = []
    for index, sid in enumerate(order):
        mark = by_section[sid]
        # Chapters run up to the next one so there are no gaps between them.
        end = by_section[order[index + 1]]["start"] if index + 1 < len(order) else mark["end"]
        marks.append({"title": project.section(sid).title, "start": mark["start"], "end": end})
    return marks


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        from abogen.domain.audio_sink import _ensure_ffmpeg

        _ensure_ffmpeg()
    except Exception:  # pragma: no cover - depends on the machine
        logger.exception("Could not prepare ffmpeg")
    found = shutil.which("ffmpeg")
    if not found:
        raise ExportError("ffmpeg is not available, so only WAV export works.")
    return found


def _escape_meta(value: Any) -> str:
    text = " ".join(str(value).split())
    for char in ("\\", "=", ";", "#"):
        text = text.replace(char, "\\" + char)
    return text


def export_audio(
    store: StudioStore,
    project: StudioProject,
    fmt: str,
    section_ids: Optional[Iterable[str]] = None,
    gap: float = DEFAULT_PARAGRAPH_GAP,
    pages: Optional[tuple] = None,
) -> Path:
    fmt = (fmt or "").lower()
    if fmt not in AUDIO_FORMATS:
        raise ExportError(f"Unsupported audio format: {fmt}")
    section_list = list(section_ids) if section_ids is not None else None
    mix = store.render_mix(project, section_list, gap, pages)
    if mix is None:
        raise ExportError("Nothing is recorded yet. Press “Record changes” first.")
    exports = store.project_dir(project.id) / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    target = exports / f"{safe_stem(project.title)}.{fmt}"
    if fmt == "wav":
        shutil.copyfile(mix, target)
        return target

    author = project.metadata.get("artist") or project.metadata.get("ARTIST") or ""
    cmd = [_ffmpeg(), "-y", "-loglevel", "error", "-i", str(mix)]
    meta_file: Optional[Path] = None
    if fmt == "m4b":
        lines = [";FFMETADATA1", f"title={_escape_meta(project.title)}"]
        if author:
            lines.append(f"artist={_escape_meta(author)}")
        lines.append("genre=Audiobook")
        for mark in chapter_marks(store, project, section_list, gap, pages):
            lines += [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={int(round(mark['start'] * 1000))}",
                f"END={max(int(round(mark['end'] * 1000)), int(round(mark['start'] * 1000)) + 1)}",
                f"title={_escape_meta(mark['title'])}",
            ]
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".ffmeta", delete=False, dir=str(exports)
        )
        with handle:
            handle.write("\n".join(lines) + "\n")
        meta_file = Path(handle.name)
        cmd += ["-i", str(meta_file), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    else:
        cmd += ["-metadata", f"title={project.title}"]
        if author:
            cmd += ["-metadata", f"artist={author}"]
    cmd += AUDIO_FORMATS[fmt]["codec"]
    if fmt == "m4b":
        cmd += ["-f", "mp4"]
    cmd.append(str(target))
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise ExportError(f"ffmpeg failed: {message[-1] if message else exc}") from exc
    finally:
        if meta_file is not None:
            meta_file.unlink(missing_ok=True)
    return target


def _section_blocks(
    project: StudioProject,
    section_ids: Optional[Iterable[str]],
    pages: Optional[tuple] = None,
):
    wanted = set(section_ids) if section_ids is not None else None
    for section in project.sections:
        if wanted is not None and section.id not in wanted:
            continue
        chosen = [
            p for p in section.paragraphs
            if pages is None or pages[0] <= p.page <= pages[1]
        ]
        if not chosen:
            continue
        title = section.title
        paragraphs = [p.text for p in chosen]
        # Chapters usually begin with their heading text; use it as the heading.
        if paragraphs[0].strip() == (title or "").strip() and chosen[0] is section.paragraphs[0]:
            paragraphs = paragraphs[1:]
        elif chosen[0] is not section.paragraphs[0]:
            title = ""  # range starts mid-chapter: no heading
        yield title, paragraphs


def export_document(
    project: StudioProject,
    fmt: str,
    section_ids: Optional[Iterable[str]] = None,
    pages: Optional[tuple] = None,
) -> bytes:
    fmt = (fmt or "").lower()
    page_layout = project.section_label == "pages"
    if fmt == "txt":
        parts: List[str] = []
        for title, paragraphs in _section_blocks(project, section_ids, pages):
            if not page_layout and title:
                parts.append(title)
            parts.extend(paragraphs)
        return ("\n\n".join(parts) + "\n").encode("utf-8")
    if fmt == "md":
        parts = [f"# {project.title}"]
        for title, paragraphs in _section_blocks(project, section_ids, pages):
            if not page_layout and title:
                parts.append(f"## {title}")
            parts.extend(paragraphs)
        return ("\n\n".join(parts) + "\n").encode("utf-8")
    if fmt == "docx":
        import docx  # type: ignore[import]
        from docx.enum.text import WD_BREAK  # type: ignore[import]

        document = docx.Document()
        document.core_properties.title = project.title
        author = project.metadata.get("artist") or project.metadata.get("ARTIST")
        if author and author != "Unknown":
            document.core_properties.author = author
        first = True
        for title, paragraphs in _section_blocks(project, section_ids, pages):
            if page_layout:
                if not first and document.paragraphs:
                    document.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)
            elif title:
                document.add_heading(title, level=1)
            for text in paragraphs:
                document.add_paragraph(text)
            first = False
        buffer = io.BytesIO()
        document.save(buffer)
        return buffer.getvalue()
    raise ExportError(f"Unsupported document format: {fmt}")
