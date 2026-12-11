"""Data model for studio projects."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional

PARAGRAPH_SPLIT = re.compile(r"\n[ \t]*\n+")
PAGE_TITLE = re.compile(r"^Page (\d+)$")

# A typical printed book page. Used to number pages when the source file has
# no page information of its own (EPUB, Markdown, text, Word without breaks).
WORDS_PER_PAGE = 300

STATUS_READY = "ready"  # audio matches the current text and voice settings
STATUS_STALE = "stale"  # audio exists but text or voice settings changed
STATUS_MISSING = "missing"  # no audio generated yet


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def split_paragraphs(text: str) -> List[str]:
    """Split text into paragraphs on blank lines, dropping empty ones."""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return [part.strip() for part in PARAGRAPH_SPLIT.split(normalized) if part.strip()]


@dataclass
class VoiceSettings:
    tts_provider: str = "kokoro"
    language: str = "en-US"
    voice: str = "af_heart"
    speed: float = 1.0
    use_gpu: bool = True

    def fingerprint(self) -> str:
        # use_gpu does not change the sound, so it is not part of the key.
        payload = json.dumps(
            [self.tts_provider, self.language, self.voice, round(float(self.speed), 3)]
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "VoiceSettings":
        data = data or {}
        defaults = cls()
        return cls(
            tts_provider=str(data.get("tts_provider", defaults.tts_provider)),
            language=str(data.get("language", defaults.language)),
            voice=str(data.get("voice", defaults.voice)),
            speed=float(data.get("speed", defaults.speed)),
            use_gpu=bool(data.get("use_gpu", defaults.use_gpu)),
        )


@dataclass
class WordTiming:
    """One spoken word.

    ``start``/``end`` are seconds from the start of the paragraph's clip.
    ``char_start``/``char_end`` index into the paragraph text; they are -1
    when the word could not be matched to the text.
    """

    text: str
    start: float
    end: float
    char_start: int = -1
    char_end: int = -1

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WordTiming":
        return cls(
            text=str(data.get("text", "")),
            start=float(data.get("start", 0.0)),
            end=float(data.get("end", 0.0)),
            char_start=int(data.get("char_start", -1)),
            char_end=int(data.get("char_end", -1)),
        )


@dataclass
class Paragraph:
    id: str
    text: str
    audio_file: Optional[str] = None  # file name inside the project's audio dir
    audio_key: Optional[str] = None  # content_key() the audio was made from
    duration: float = 0.0
    words: List[WordTiming] = field(default_factory=list)
    timing_exact: bool = False  # True when timings came from the engine
    page: int = 1  # page the paragraph starts on
    audio_text: Optional[str] = None  # the text the current audio was made from

    def content_key(self, voice: VoiceSettings) -> str:
        payload = f"{voice.fingerprint()}\n{self.text}"
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:20]

    def status(self, voice: VoiceSettings) -> str:
        if not self.audio_file:
            return STATUS_MISSING
        if self.audio_key != self.content_key(voice):
            return STATUS_STALE
        return STATUS_READY

    def clear_audio(self) -> None:
        self.audio_text = None
        self.audio_file = None
        self.audio_key = None
        self.duration = 0.0
        self.words = []
        self.timing_exact = False

    @classmethod
    def create(cls, text: str, page: int = 1) -> "Paragraph":
        return cls(id=new_id("p"), text=text, page=page)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Paragraph":
        return cls(
            id=str(data["id"]),
            text=str(data.get("text", "")),
            audio_file=data.get("audio_file"),
            audio_key=data.get("audio_key"),
            duration=float(data.get("duration", 0.0)),
            words=[WordTiming.from_dict(w) for w in data.get("words", [])],
            timing_exact=bool(data.get("timing_exact", False)),
            page=max(1, int(data.get("page", 1) or 1)),
            audio_text=data.get("audio_text"),
        )


@dataclass
class Section:
    """A chapter or page of the document."""

    id: str
    title: str
    paragraphs: List[Paragraph] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.paragraphs)

    @classmethod
    def create(cls, title: str, text: str) -> "Section":
        return cls(
            id=new_id("s"),
            title=title,
            paragraphs=[Paragraph.create(t) for t in split_paragraphs(text)],
        )

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Section":
        return cls(
            id=str(data["id"]),
            title=str(data.get("title", "")),
            paragraphs=[Paragraph.from_dict(p) for p in data.get("paragraphs", [])],
        )


@dataclass
class StudioProject:
    id: str
    title: str
    source_filename: str = ""
    section_label: str = "chapters"  # "chapters" or "pages"
    page_source: str = "estimated"  # "source" (from the file) or "estimated"
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    sections: List[Section] = field(default_factory=list)
    metadata: Dict[str, str] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0
    version: int = 1

    # -- lookups -----------------------------------------------------------
    def section(self, section_id: str) -> Section:
        for section in self.sections:
            if section.id == section_id:
                return section
        raise KeyError(f"Unknown section: {section_id}")

    def find_paragraph(self, paragraph_id: str) -> tuple[Section, Paragraph]:
        for section in self.sections:
            for paragraph in section.paragraphs:
                if paragraph.id == paragraph_id:
                    return section, paragraph
        raise KeyError(f"Unknown paragraph: {paragraph_id}")

    def iter_paragraphs(
        self,
        section_ids: Optional[Iterable[str]] = None,
        pages: Optional[tuple] = None,
    ):
        """Yield (section, paragraph), optionally limited to some sections
        and/or an inclusive (first, last) page range."""
        wanted = set(section_ids) if section_ids is not None else None
        for section in self.sections:
            if wanted is not None and section.id not in wanted:
                continue
            for paragraph in section.paragraphs:
                if pages is not None and not (pages[0] <= paragraph.page <= pages[1]):
                    continue
                yield section, paragraph

    @property
    def page_count(self) -> int:
        return max((p.page for _, p in self.iter_paragraphs()), default=1)

    def assign_pages(self) -> None:
        """Number pages from the source ("Page N" sections) or by word count."""
        sources = [PAGE_TITLE.match(s.title or "") for s in self.sections]
        if self.sections and all(sources):
            self.page_source = "source"
            for section, match in zip(self.sections, sources):
                for paragraph in section.paragraphs:
                    paragraph.page = int(match.group(1))
            return
        self.page_source = "estimated"
        words_before = 0
        for _, paragraph in self.iter_paragraphs():
            paragraph.page = 1 + words_before // WORDS_PER_PAGE
            words_before += len(paragraph.text.split())

    @property
    def text(self) -> str:
        return "\n\n".join(section.text for section in self.sections)

    # -- serialization -----------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StudioProject":
        return cls(
            id=str(data["id"]),
            title=str(data.get("title", "")),
            source_filename=str(data.get("source_filename", "")),
            section_label=str(data.get("section_label", "chapters")),
            page_source=str(data.get("page_source", "estimated")),
            voice=VoiceSettings.from_dict(data.get("voice")),
            sections=[Section.from_dict(s) for s in data.get("sections", [])],
            metadata={str(k): str(v) for k, v in (data.get("metadata") or {}).items()},
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            version=int(data.get("version", 1)),
        )
