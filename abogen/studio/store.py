"""On-disk storage for studio projects.

Layout::

    <studio root>/<project id>/project.json
    <studio root>/<project id>/audio/<paragraph id>_<audio key>.wav
    <studio root>/<project id>/source/<original upload>

The root is ``$ABOGEN_STUDIO_DIR`` if set, else ``$ABOGEN_DATA/studio``, else
``/data/studio`` in containers, else the platform's user data folder.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import tempfile
import threading
import time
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


def _check_id(value: str) -> str:
    if not _ID_RE.match(value or ""):
        raise KeyError(f"Invalid id: {value!r}")
    return value


class StudioStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else get_studio_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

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
    ) -> StudioProject:
        """Create a project from an ``abogen.text_extractor.ExtractionResult``."""
        metadata = dict(getattr(extraction, "metadata", {}) or {})
        title = metadata.get("title") or Path(source_filename).stem
        sections = [(c.title, c.text) for c in extraction.chapters]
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

    def save(self, project: StudioProject) -> None:
        project.updated_at = time.time()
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
                paragraph = Paragraph.create(text)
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
    ) -> Paragraph:
        _, paragraph = project.find_paragraph(paragraph_id)
        key = paragraph.content_key(project.voice)
        filename = f"{paragraph.id}_{key}.wav"
        target = self.audio_dir(project.id) / filename
        write_wav(target, samples, sample_rate)
        if paragraph.audio_file and paragraph.audio_file != filename:
            self._remove_audio_file(project, paragraph)
        paragraph.audio_file = filename
        paragraph.audio_key = key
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
    ) -> Dict[str, Any]:
        """Lay the paragraphs that have audio end to end.

        Paragraphs without audio are listed with ``start``/``end`` of None so
        the editor can show them as "not generated yet".
        """
        entries: List[Dict[str, Any]] = []
        cursor = 0.0
        for section, paragraph in project.iter_paragraphs(section_ids):
            status = paragraph.status(project.voice)
            entry: Dict[str, Any] = {
                "section_id": section.id,
                "paragraph_id": paragraph.id,
                "status": status,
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
