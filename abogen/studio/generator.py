"""Background audio generation for studio projects.

One worker thread runs generation jobs in order. A job synthesizes a list of
paragraphs; each paragraph is saved as soon as its audio is ready, so the
editor can play finished paragraphs while the rest are still generating.

The synthesis backend is pluggable. ``TTSBackend`` uses Abogen's own engines
(Kokoro, Supertonic) through ``Pipeline.stream_batch`` so a GPU can batch
paragraphs together; tests pass a fake backend.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Protocol, Sequence, Tuple

import numpy as np

from .alignment import align_tokens, proportional_timings
from .models import STATUS_READY, VoiceSettings
from .store import StudioStore

logger = logging.getLogger(__name__)

SAMPLE_RATE = 24000

TokenTuple = Tuple[str, Optional[float], Optional[float]]


@dataclass
class ParagraphAudio:
    samples: np.ndarray
    sample_rate: int
    tokens: List[TokenTuple]  # empty when the engine has no word timings


class SynthesisBackend(Protocol):
    def synthesize(
        self, texts: Sequence[str], voice: VoiceSettings
    ) -> Iterator[Tuple[int, ParagraphAudio]]:
        """Yield (index into texts, audio) for each text, in order."""
        ...


class TTSBackend:
    """Synthesis through Abogen's TTS plugins, GPU or CPU."""

    def __init__(self) -> None:
        self._pipelines: Dict[Tuple[str, str, str], Any] = {}
        self._lock = threading.Lock()

    def _pipeline(self, voice: VoiceSettings) -> Tuple[Any, bool]:
        from abogen.domain.enums import Language
        from abogen.domain.pipeline_factory import create_pipeline_for_job, resolve_device

        language = Language.from_str(voice.language)
        provider = (voice.tts_provider or "kokoro").strip().lower()
        device = "cpu" if provider == "supertonic" else resolve_device(voice.use_gpu)
        key = (provider, language.value, device)
        with self._lock:
            pipeline = self._pipelines.get(key)
            if pipeline is None:
                logger.info("[studio] Creating %s pipeline on %s for %s", provider, device, language.value)
                pipeline = create_pipeline_for_job(provider, language, device != "cpu")
                self._pipelines[key] = pipeline
        return pipeline, device != "cpu"

    def unload(self) -> None:
        """Drop the loaded voice models so their memory is given back."""
        with self._lock:
            self._pipelines.clear()
        from abogen.studio.storage import free_gpu_memory

        free_gpu_memory()

    @property
    def loaded(self) -> bool:
        return bool(self._pipelines)

    def _prepare_text(self, text: str, voice: VoiceSettings) -> str:
        if (voice.tts_provider or "kokoro").lower() == "supertonic":
            return text
        try:
            from abogen.kokoro_text_normalization import normalize_for_pipeline

            return normalize_for_pipeline(text)
        except Exception:
            logger.exception("[studio] Text normalization failed; using raw text")
            return text

    def synthesize(
        self, texts: Sequence[str], voice: VoiceSettings
    ) -> Iterator[Tuple[int, ParagraphAudio]]:
        from abogen.domain.audio_helpers import to_float32
        from abogen.domain.enums import Language
        from abogen.domain.split_pattern import get_split_pattern

        pipeline, uses_gpu = self._pipeline(voice)
        language = Language.from_str(voice.language)
        provider = (voice.tts_provider or "kokoro").strip().lower()
        voice_choice: Any = voice.voice
        if provider != "supertonic" and voice.voice and "*" in voice.voice:
            from abogen.domain.voice_loader import resolve_voice

            voice_choice = resolve_voice(voice.voice, pipeline, uses_gpu)
        split_pattern = get_split_pattern(language, "Disabled")

        def calls():
            for text in texts:
                # Paragraphs are spoken as one line; single newlines inside a
                # paragraph would otherwise split the engine segments.
                prepared = self._prepare_text(" ".join(text.split()), voice)
                call: Dict[str, Any] = dict(
                    text=prepared, voice=voice_choice, speed=voice.speed, split_pattern=split_pattern
                )
                if provider == "supertonic":
                    call["total_steps"] = 5
                yield call

        current_index: Optional[int] = None
        chunks: List[np.ndarray] = []
        tokens: List[TokenTuple] = []
        elapsed = 0.0

        def finish() -> Tuple[int, ParagraphAudio]:
            samples = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
            return current_index, ParagraphAudio(samples, SAMPLE_RATE, list(tokens))

        for index, segment in pipeline.stream_batch(calls()):
            if current_index is not None and index != current_index:
                yield finish()
                chunks, tokens, elapsed = [], [], 0.0
            current_index = index
            audio = to_float32(getattr(segment, "audio", None))
            for token in getattr(segment, "tokens", None) or []:
                start = getattr(token, "start_ts", None)
                end = getattr(token, "end_ts", None)
                if end is None or end <= 0:
                    # Engines report "no timing" (punctuation, unaligned
                    # words) as 0.0; let the aligner fill those in.
                    start = end = None
                tokens.append(
                    (
                        getattr(token, "text", ""),
                        elapsed + start if start is not None else None,
                        elapsed + end if end is not None else None,
                    )
                )
            chunks.append(audio)
            elapsed += audio.shape[0] / float(SAMPLE_RATE)
        if current_index is not None:
            yield finish()

    def dispose(self) -> None:
        with self._lock:
            for pipeline in self._pipelines.values():
                try:
                    pipeline.dispose()
                except Exception:
                    pass
            self._pipelines.clear()


_DOWNLOAD_HINTS = ("huggingface", "hf_hub", "403", "connection", "resolve host", "timed out", "offline", "urlopen")


def friendly_error(exc: BaseException) -> str:
    """Turn common engine failures into something an author can act on."""
    message = str(exc) or exc.__class__.__name__
    lowered = message.lower()
    if any(hint in lowered for hint in _DOWNLOAD_HINTS):
        return (
            "Couldn't download the voice model. The first recording needs an internet "
            "connection (about 330 MB, once). Check the connection and try again. "
            f"Details: {message}"
        )
    if "out of memory" in lowered or "cuda error" in lowered:
        return (
            "The graphics card ran out of memory. Close other programs that use the GPU, "
            "or untick Use GPU in the Voice panel to record on the CPU. "
            f"Details: {message}"
        )
    if "espeak" in lowered:
        return f"espeak-ng isn't installed or couldn't be found. Install it and restart. Details: {message}"
    return message


@dataclass
class GenerationJob:
    id: str
    project_id: str
    paragraph_ids: List[str]
    status: str = "queued"  # queued, running, done, failed, cancelled
    done: int = 0
    skipped: int = 0
    error: Optional[str] = None
    current_paragraph: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    cancel_requested: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "status": self.status,
            "total": len(self.paragraph_ids),
            "done": self.done,
            "skipped": self.skipped,
            "error": self.error,
            "current_paragraph": self.current_paragraph,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class StudioGenerator:
    def __init__(
        self,
        store: StudioStore,
        backend_factory: Callable[[], SynthesisBackend] = TTSBackend,
        *,
        autostart: bool = True,
    ) -> None:
        self.store = store
        self._autostart = autostart
        self._backend_factory = backend_factory
        self._backend: Optional[SynthesisBackend] = None
        self._jobs: Dict[str, GenerationJob] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    # -- public API --------------------------------------------------------
    def submit(
        self,
        project_id: str,
        *,
        section_ids: Optional[Sequence[str]] = None,
        paragraph_ids: Optional[Sequence[str]] = None,
        only_needed: bool = True,
        pages: Optional[Tuple[int, int]] = None,
    ) -> GenerationJob:
        """Queue generation for paragraphs.

        With ``only_needed`` (the default) paragraphs whose audio is already
        up to date are skipped, so "regenerate" only redoes edited ones.
        """
        project = self.store.load(project_id)
        wanted = set(paragraph_ids) if paragraph_ids is not None else None
        ids: List[str] = []
        for _section, paragraph in project.iter_paragraphs(section_ids, pages):
            if wanted is not None and paragraph.id not in wanted:
                continue
            if only_needed and paragraph.status(project.voice) == STATUS_READY:
                continue
            ids.append(paragraph.id)
        job = GenerationJob(id=uuid.uuid4().hex[:12], project_id=project_id, paragraph_ids=ids)
        with self._lock:
            self._jobs[job.id] = job
        if not ids:
            job.status = "done"
            job.finished_at = time.time()
            return job
        self._queue.put(job.id)
        if self._autostart:
            self._ensure_thread()
        return job

    def get(self, job_id: str) -> GenerationJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def jobs_for(self, project_id: str) -> List[GenerationJob]:
        with self._lock:
            return [j for j in self._jobs.values() if j.project_id == project_id]

    def cancel(self, job_id: str) -> GenerationJob:
        job = self.get(job_id)
        job.cancel_requested = True
        if job.status == "queued":
            job.status = "cancelled"
            job.finished_at = time.time()
        return job

    def busy_project_ids(self) -> List[str]:
        """Documents with a queued or running render."""
        with self._lock:
            return sorted({j.project_id for j in self._jobs.values() if j.status in ("queued", "running")})

    @property
    def voice_loaded(self) -> bool:
        backend = self._backend
        if backend is None:
            return False
        return bool(getattr(backend, "loaded", True))

    def unload_voice(self) -> bool:
        """Free the voice model's memory. Returns False while rendering."""
        if self.busy_project_ids():
            return False
        backend = self._backend
        if backend is not None and hasattr(backend, "unload"):
            backend.unload()
        return True

    def run_job_now(self, job_id: str) -> GenerationJob:
        """Run a queued job on the calling thread (used by tests and CLI)."""
        job = self.get(job_id)
        self._run(job)
        return job

    # -- worker ------------------------------------------------------------
    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._worker, name="studio-generator", daemon=True)
            self._thread.start()

    # The voice model is unloaded after this long with nothing to render.
    IDLE_UNLOAD_SECONDS = 15 * 60

    def _worker(self) -> None:
        while True:
            try:
                job_id = self._queue.get(timeout=self.IDLE_UNLOAD_SECONDS)
            except queue.Empty:
                if self.voice_loaded:
                    logger.info("[studio] Idle: unloading the voice model to free memory")
                    self.unload_voice()
                continue
            try:
                job = self.get(job_id)
            except KeyError:
                continue
            self._run(job)

    def _backend_instance(self) -> SynthesisBackend:
        if self._backend is None:
            self._backend = self._backend_factory()
        return self._backend

    def _run(self, job: GenerationJob) -> None:
        with self._lock:
            if job.status != "queued":
                return  # already taken, finished or cancelled
            job.status = "running"
        try:
            project = self.store.load(job.project_id)
            voice = project.voice
            texts: List[str] = []
            ids: List[str] = []
            for paragraph_id in job.paragraph_ids:
                try:
                    _, paragraph = project.find_paragraph(paragraph_id)
                except KeyError:
                    job.skipped += 1
                    continue
                ids.append(paragraph_id)
                texts.append(paragraph.text)

            backend = self._backend_instance()
            for index, audio in backend.synthesize(texts, voice):
                if job.cancel_requested:
                    job.status = "cancelled"
                    break
                job.current_paragraph = ids[index]
                try:
                    saved = self._save_audio(job.project_id, ids[index], texts[index], voice, audio)
                except KeyError:  # the document was deleted
                    job.status = "cancelled"
                    break
                if saved:
                    job.done += 1
                else:
                    job.skipped += 1
            else:
                job.status = "done"
        except Exception as exc:  # pragma: no cover - exercised with real engines
            logger.exception("[studio] Generation job %s failed", job.id)
            job.status = "failed"
            job.error = friendly_error(exc)
        finally:
            job.current_paragraph = None
            job.finished_at = time.time()

    def _save_audio(
        self,
        project_id: str,
        paragraph_id: str,
        text: str,
        voice: VoiceSettings,
        audio: ParagraphAudio,
    ) -> bool:
        with self.store.editing(project_id) as project:
            try:
                _, paragraph = project.find_paragraph(paragraph_id)
            except KeyError:
                return False  # deleted while generating
            if paragraph.text != text:
                return False  # edited while generating; it stays stale
            duration = len(audio.samples) / float(audio.sample_rate or SAMPLE_RATE)
            if audio.tokens:
                words = align_tokens(paragraph.text, audio.tokens)
                exact = True
            else:
                words = proportional_timings(paragraph.text, duration)
                exact = False
            self.store.set_paragraph_audio(
                project,
                paragraph_id,
                audio.samples,
                audio.sample_rate,
                words,
                exact=exact,
                voice=voice,
            )
        return True
