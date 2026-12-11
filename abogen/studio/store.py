"""On-disk storage for studio projects.

Layout::

    <studio root>/<project id>/project.json
    <studio root>/<project id>/audio/<paragraph id>_<audio key>.wav
    <studio root>/<project id>/source/<original upload>

The root is ``$ABOGEN_STUDIO_DIR`` if set, else ``$ABOGEN_DATA/studio``, else
``/data/studio`` in containers, else the platform's user data folder.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import numpy as np

from .models import (
    Paragraph,
    Section,
    StudioProject,
    VoiceSettings,
    WordTiming,
    new_id,
    split_paragraphs,
)

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DEFAULT_PARAGRAPH_GAP = 0.4  # seconds of silence between paragraphs on playback


def get_studio_root() -> Path:
    override = os.environ.get("ABOGEN_STUDIO_DIR")
    if override:
        root = Path(override)
    else:
        data_root = os.environ.get("ABOGEN_DATA") or os.environ.get("ABOGEN_DATA_DIR")
        if data_root:
            root = Path(data_root) / "studio"
        elif os.path.isdir("/data") and os.access("/data", os.W_OK):
            root = Path("/data") / "studio"
        else:
            from platformdirs import user_data_dir

            root = Path(user_data_dir("abogen", appauthor=False)) / "studio"
    root.mkdir(parents=True, exist_ok=True)
    return root


# Titles that files often carry but that say nothing about the document.
_GENERIC_TITLES = {
    "", "about:blank", "untitled", "untitled document", "document", "document1",
    "word document", "microsoft word document", "title", "none",
}
_UPLOAD_PREFIX = re.compile(r"^[0-9a-f]{32}_")


def _looks_generic(title: Optional[str], extra: Iterable[str] = ()) -> bool:
    text = (title or "").strip()
    return (
        text.lower() in _GENERIC_TITLES
        or text.lower() in extra
        or bool(_UPLOAD_PREFIX.match(text))
        or text.lower().startswith("microsoft word - ")
    )


def pick_title(candidate: Optional[str], source_filename: str, extra: Iterable[str] = ()) -> str:
    """The document's own title when it has a real one, else its file name."""
    if not _looks_generic(candidate, set(extra)):
        return str(candidate).strip()
    stem = _UPLOAD_PREFIX.sub("", Path(source_filename or "").stem)
    return stem.replace("_", " ").strip() or "Untitled"


def _check_id(value: str) -> str:
    if not _ID_RE.match(value or ""):
        raise KeyError(f"Invalid id: {value!r}")
    return value


class StudioStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else get_studio_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Bumped on every save so open editors can tell that a project
        # changed elsewhere (another window, the assistant, an outside agent).
        self._boot = uuid.uuid4().hex[:8]
        self._revisions: Dict[str, int] = {}

    # -- paths -------------------------------------------------------------
    def project_dir(self, project_id: str) -> Path:
        return self.root / _check_id(project_id)

    def audio_dir(self, project_id: str) -> Path:
        path = self.project_dir(project_id) / "audio"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def audio_path(self, project: StudioProject, paragraph: Paragraph) -> Optional[Path]:
        if not paragraph.audio_file:
            return None
        return self.audio_dir(project.id) / paragraph.audio_file

    # -- create / load / save ----------------------------------------------
    def create_project(
        self,
        title: str,
        sections: Sequence[tuple[str, str]],
        *,
        source_filename: str = "",
        section_label: str = "chapters",
        voice: Optional[VoiceSettings] = None,
        metadata: Optional[Dict[str, str]] = None,
        source_path: Optional[Path] = None,
    ) -> StudioProject:
        now = time.time()
        project = StudioProject(
            id=new_id("proj"),
            title=title or source_filename or "Untitled",
            source_filename=source_filename,
            section_label=section_label,
            voice=voice or VoiceSettings(),
            sections=[Section.create(t, text) for t, text in sections if text.strip()],
            metadata=dict(metadata or {}),
            created_at=now,
            updated_at=now,
        )
        if not project.sections:
            project.sections = [Section.create(project.title, "")]
        project.assign_pages()
        directory = self.project_dir(project.id)
        directory.mkdir(parents=True, exist_ok=True)
        if source_path is not None and Path(source_path).exists():
            source_dir = directory / "source"
            source_dir.mkdir(exist_ok=True)
            shutil.copy2(source_path, source_dir / (source_filename or Path(source_path).name))
        self.save(project)
        return project

    def create_from_extraction(
        self,
        extraction: Any,
        *,
        source_filename: str,
        section_label: str = "chapters",
        voice: Optional[VoiceSettings] = None,
        source_path: Optional[Path] = None,
        stored_name: Optional[str] = None,
    ) -> StudioProject:
        """Create a project from an ``abogen.text_extractor.ExtractionResult``.

        ``stored_name`` is the stem the upload was saved under; extractors use
        it as a fallback title, so it is replaced by the real file name."""
        metadata = dict(getattr(extraction, "metadata", {}) or {})
        extra = {stored_name.lower()} if stored_name else set()
        title = pick_title(metadata.get("title"), source_filename, extra)
        metadata["title"] = title
        sections = [
            (title if _looks_generic(c.title, extra) else c.title, c.text)
            for c in extraction.chapters
        ]
        return self.create_project(
            title,
            sections,
            source_filename=source_filename,
            section_label=section_label,
            voice=voice,
            metadata=metadata,
            source_path=source_path,
        )

    def load(self, project_id: str) -> StudioProject:
        path = self.project_dir(project_id) / "project.json"
        if not path.exists():
            raise KeyError(f"Unknown project: {project_id}")
        with self._lock:
            data = json.loads(path.read_text(encoding="utf-8"))
        return StudioProject.from_dict(data)

    @contextlib.contextmanager
    def editing(self, project_id: str):
        """Load a project, yield it for changes, and save it, under one lock."""
        with self._lock:
            project = self.load(project_id)
            yield project
            self.save(project)

    def revision(self, project_id: str) -> str:
        with self._lock:
            return f"{self._boot}:{self._revisions.get(project_id, 0)}"

    def save(self, project: StudioProject) -> None:
        project.updated_at = time.time()
        with self._lock:
            self._revisions[project.id] = self._revisions.get(project.id, 0) + 1
        directory = self.project_dir(project.id)
        directory.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(project.to_dict(), ensure_ascii=False, indent=1)
        with self._lock:
            fd, tmp = tempfile.mkstemp(prefix=".project-", suffix=".json", dir=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                os.replace(tmp, directory / "project.json")
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise

    def list_projects(self) -> List[Dict[str, Any]]:
        summaries: List[Dict[str, Any]] = []
        if not self.root.is_dir():
            return summaries
        for child in sorted(self.root.iterdir()):
            if not (child / "project.json").exists():
                continue
            try:
                project = self.load(child.name)
            except (KeyError, ValueError, json.JSONDecodeError):
                continue
            summaries.append(self.summary(project))
        summaries.sort(key=lambda item: item["updated_at"], reverse=True)
        return summaries

    def delete(self, project_id: str) -> None:
        directory = self.project_dir(project_id)
        with self._lock:
            if directory.exists():
                shutil.rmtree(directory)

    # -- summaries ---------------------------------------------------------
    def summary(self, project: StudioProject) -> Dict[str, Any]:
        counts = {"ready": 0, "stale": 0, "missing": 0}
        for _, paragraph in project.iter_paragraphs():
            counts[paragraph.status(project.voice)] += 1
        return {
            "id": project.id,
            "title": project.title,
            "source_filename": project.source_filename,
            "section_label": project.section_label,
            "sections": len(project.sections),
            "pages": project.page_count,
            "paragraphs": sum(counts.values()),
            "audio": counts,
            "created_at": project.created_at,
            "updated_at": project.updated_at,
        }

    # -- editing -----------------------------------------------------------
    def update_section_text(
        self, project: StudioProject, section_id: str, new_text: str
    ) -> Dict[str, List[str]]:
        """Replace a section's text, keeping paragraph ids (and audio) where
        the paragraph text did not change.

        Returns the ids of changed, added and removed paragraphs.
        """
        section = project.section(section_id)
        old = section.paragraphs
        new_texts = split_paragraphs(new_text)
        matcher = difflib.SequenceMatcher(
            a=[p.text for p in old], b=new_texts, autojunk=False
        )
        result: List[Paragraph] = []
        changed: List[str] = []
        added: List[str] = []
        removed: List[Paragraph] = []
        for op, a0, a1, b0, b1 in matcher.get_opcodes():
            if op == "equal":
                result.extend(old[a0:a1])
                continue
            olds = old[a0:a1]
            news = new_texts[b0:b1]
            paired = min(len(olds), len(news))
            for paragraph, text in zip(olds[:paired], news[:paired]):
                paragraph.text = text  # keeps its id; status becomes stale
                result.append(paragraph)
                changed.append(paragraph.id)
            for text in news[paired:]:
                if result:
                    page = result[-1].page
                elif old:
                    page = old[0].page
                else:
                    page = 1
                paragraph = Paragraph.create(text, page=page)
                result.append(paragraph)
                added.append(paragraph.id)
            removed.extend(olds[paired:])
        section.paragraphs = result
        for paragraph in removed:
            self._remove_audio_file(project, paragraph)
        return {
            "changed": changed,
            "added": added,
            "removed": [p.id for p in removed],
        }

    def update_paragraph_text(
        self, project: StudioProject, paragraph_id: str, new_text: str
    ) -> Dict[str, List[str]]:
        """Edit one paragraph. Blank lines in ``new_text`` split it."""
        section, paragraph = project.find_paragraph(paragraph_id)
        texts = [p.text for p in section.paragraphs]
        index = next(i for i, p in enumerate(section.paragraphs) if p.id == paragraph_id)
        texts[index] = new_text
        return self.update_section_text(project, section.id, "\n\n".join(texts))

    def set_voice(self, project: StudioProject, voice: VoiceSettings) -> None:
        project.voice = voice

    # -- audio -------------------------------------------------------------
    def set_paragraph_audio(
        self,
        project: StudioProject,
        paragraph_id: str,
        samples: np.ndarray,
        sample_rate: int,
        words: Sequence[WordTiming],
        *,
        exact: bool,
        voice: Optional[VoiceSettings] = None,
    ) -> Paragraph:
        """Store a paragraph's audio. ``voice`` is the voice it was made with
        (defaults to the project's current voice)."""
        _, paragraph = project.find_paragraph(paragraph_id)
        key = paragraph.content_key(voice or project.voice)
        filename = f"{paragraph.id}_{key}.wav"
        target = self.audio_dir(project.id) / filename
        write_wav(target, samples, sample_rate)
        if paragraph.audio_file and paragraph.audio_file != filename:
            self._remove_audio_file(project, paragraph)
        paragraph.audio_file = filename
        paragraph.audio_key = key
        paragraph.audio_text = paragraph.text
        paragraph.duration = round(len(samples) / float(sample_rate), 4) if sample_rate else 0.0
        paragraph.words = list(words)
        paragraph.timing_exact = exact
        return paragraph

    def _remove_audio_file(self, project: StudioProject, paragraph: Paragraph) -> None:
        path = self.audio_path(project, paragraph)
        if path is not None and path.exists():
            try:
                path.unlink()
            except OSError:
                pass

    # -- playback timeline -------------------------------------------------
    def timeline(
        self,
        project: StudioProject,
        section_ids: Optional[Iterable[str]] = None,
        gap: float = DEFAULT_PARAGRAPH_GAP,
        pages: Optional[tuple] = None,
    ) -> Dict[str, Any]:
        """Lay the paragraphs that have audio end to end.

        Paragraphs without audio are listed with ``start``/``end`` of None so
        the editor can show them as "not generated yet".
        """
        entries: List[Dict[str, Any]] = []
        cursor = 0.0
        for section, paragraph in project.iter_paragraphs(section_ids, pages):
            status = paragraph.status(project.voice)
            entry: Dict[str, Any] = {
                "section_id": section.id,
                "paragraph_id": paragraph.id,
                "page": paragraph.page,
                "status": status,
                "recorded_text": paragraph.audio_text if paragraph.audio_file else None,
                "start": None,
                "end": None,
                "duration": paragraph.duration,
                "timing_exact": paragraph.timing_exact,
                "words": [],
            }
            if paragraph.audio_file:
                entry["start"] = round(cursor, 4)
                entry["end"] = round(cursor + paragraph.duration, 4)
                entry["words"] = [
                    {
                        "text": w.text,
                        "start": round(cursor + w.start, 4),
                        "end": round(cursor + w.end, 4),
                        "char_start": w.char_start,
                        "char_end": w.char_end,
                    }
                    for w in paragraph.words
                ]
                cursor += paragraph.duration + gap
            entries.append(entry)
        total = max(cursor - gap, 0.0) if any(e["start"] is not None for e in entries) else 0.0
        return {"duration": round(total, 4), "gap": gap, "paragraphs": entries}


    # -- mixed audio for playback and export ---------------------------------
    def render_mix(
        self,
        project: StudioProject,
        section_ids: Optional[Iterable[str]] = None,
        gap: float = DEFAULT_PARAGRAPH_GAP,
        pages: Optional[tuple] = None,
    ) -> Optional[Path]:
        """Join paragraph clips exactly as ``timeline()`` lays them out.

        The result is cached by the clips it contains, so it is only rebuilt
        after audio changes. Returns None when nothing has audio yet.
        """
        clips: List[Path] = []
        for _section, paragraph in project.iter_paragraphs(section_ids, pages):
            path = self.audio_path(project, paragraph)
            if path is not None and path.exists():
                clips.append(path)
        if not clips:
            return None
        digest = hashlib.sha1(
            json.dumps([c.name for c in clips] + [gap]).encode("utf-8")
        ).hexdigest()[:16]
        cache_dir = self.project_dir(project.id) / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / f"mix_{digest}.wav"
        if target.exists():
            return target
        for stale in cache_dir.glob("mix_*.wav"):
            try:
                stale.unlink()
            except OSError:
                pass
        rate: Optional[int] = None
        parts: List[np.ndarray] = []
        for index, clip in enumerate(clips):
            data, clip_rate = read_wav(clip)
            if rate is None:
                rate = clip_rate
            elif clip_rate != rate:
                data = _resample(data, clip_rate, rate)
            if index:
                parts.append(np.zeros(int(round(gap * rate)), dtype=np.float32))
            parts.append(data)
        write_wav(target, np.concatenate(parts), rate or 24000)
        return target

    def peaks(self, path: Path, buckets_per_second: int = 50) -> Dict[str, Any]:
        """Min/max pairs for drawing a waveform."""
        data, rate = read_wav(path)
        if data.size == 0:
            return {"sample_rate": rate, "duration": 0.0, "peaks": []}
        per_bucket = max(1, int(rate / buckets_per_second))
        usable = (data.size // per_bucket) * per_bucket
        peaks: List[float] = []
        if usable:
            frames = data[:usable].reshape(-1, per_bucket)
            mins = frames.min(axis=1)
            maxs = frames.max(axis=1)
            stacked = np.empty(mins.size * 2, dtype=np.float32)
            stacked[0::2] = mins
            stacked[1::2] = maxs
            peaks = [round(float(v), 3) for v in stacked]
        return {
            "sample_rate": rate,
            "duration": round(data.size / float(rate), 4),
            "buckets_per_second": rate / float(per_bucket),
            "peaks": peaks,
        }


def _resample(data: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if source_rate == target_rate or data.size == 0:
        return data
    length = int(round(data.size * target_rate / float(source_rate)))
    positions = np.linspace(0, data.size - 1, length)
    return np.interp(positions, np.arange(data.size), data).astype(np.float32)


def write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    """Write mono float or int16 samples as 16-bit PCM WAV."""
    data = np.asarray(samples)
    if data.ndim > 1:
        data = data.reshape(-1)
    if data.dtype != np.int16:
        data = np.clip(data.astype(np.float32), -1.0, 1.0)
        data = (data * 32767.0).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(data.tobytes())
    os.replace(tmp, path)


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
        width = handle.getsampwidth()
        channels = handle.getnchannels()
    if width != 2:
        raise ValueError(f"Unsupported WAV sample width: {width}")
    data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32767.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate
