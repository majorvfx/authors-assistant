"""TTSBackend with a stand-in for Abogen's pipeline (no model download)."""

import numpy as np
import pytest

from abogen.studio.generator import SAMPLE_RATE, TTSBackend
from abogen.studio.models import VoiceSettings
from abogen.tts_plugin.utils import Segment, Token


class FakePipeline:
    """Mimics Pipeline.stream_batch: Kokoro-style segments with per-word
    tokens whose times are relative to each segment."""

    def __init__(self):
        self.calls = []

    def stream_batch(self, calls):
        for index, call in enumerate(calls):
            self.calls.append(call)
            words = call["text"].split()
            # Two engine segments per paragraph, like long text re-chunked.
            half = max(1, len(words) // 2)
            for part in (words[:half], words[half:]):
                if not part:
                    continue
                tokens = []
                for n, word in enumerate(part):
                    tokens.append(Token(text=word.strip(".,"), whitespace=" ", start_ts=n * 0.25, end_ts=(n + 1) * 0.25))
                tokens.append(Token(text=".", whitespace="", start_ts=0.0, end_ts=0.0))  # no timing
                audio = np.zeros(int(len(part) * 0.25 * SAMPLE_RATE), dtype=np.float32)
                yield index, Segment(graphemes=" ".join(part), audio=audio, tokens=tokens)

    def dispose(self):
        pass


@pytest.fixture
def fake_pipeline(monkeypatch):
    import abogen.domain.pipeline_factory as factory

    pipeline = FakePipeline()
    created = []

    def create(provider, language, use_gpu):
        created.append((provider, language, use_gpu))
        return pipeline

    monkeypatch.setattr(factory, "create_pipeline_for_job", create)
    monkeypatch.setattr(factory, "resolve_device", lambda use_gpu: "cuda" if use_gpu else "cpu")
    return pipeline, created


def test_backend_turns_segments_into_paragraph_audio(fake_pipeline):
    pipeline, created = fake_pipeline
    backend = TTSBackend()
    texts = ["One two three four.", "Five six\nseven eight nine ten."]

    results = list(backend.synthesize(texts, VoiceSettings(use_gpu=False, speed=1.1)))

    assert [index for index, _ in results] == [0, 1]
    first = results[0][1]
    assert first.sample_rate == SAMPLE_RATE
    assert first.samples.shape[0] == int(2 * 0.25 * SAMPLE_RATE) * 2
    words = [t for t in first.tokens if t[0] != "."]
    assert [w[0] for w in words] == ["One", "two", "three", "four"]
    # Second segment's times continue after the first segment's audio.
    assert words[2][1] == pytest.approx(0.5) and words[3][2] == pytest.approx(1.0)
    # Tokens without timing come through as None, not as time zero.
    assert all(t[1] is None for t in first.tokens if t[0] == ".")
    # Newlines inside a paragraph don't split it into lines for the engine.
    assert "\n" not in pipeline.calls[1]["text"]
    assert pipeline.calls[0]["speed"] == 1.1 and pipeline.calls[0]["split_pattern"] == "\n"
    assert created and created[0][0] == "kokoro" and created[0][2] is False


def test_backend_reuses_the_pipeline(fake_pipeline):
    _pipeline, created = fake_pipeline
    backend = TTSBackend()
    voice = VoiceSettings(use_gpu=True)
    list(backend.synthesize(["Hello there."], voice))
    list(backend.synthesize(["Again."], voice))
    assert len(created) == 1 and created[0][2] is True


def test_backend_output_aligns_to_paragraph_text(fake_pipeline, tmp_path):
    from abogen.studio import StudioStore
    from abogen.studio.generator import StudioGenerator

    store = StudioStore(tmp_path / "studio")
    project = store.create_project("Book", [("One", "The keeper climbed the stairs, slowly.")])
    generator = StudioGenerator(store, backend_factory=TTSBackend, autostart=False)
    job = generator.submit(project.id)
    generator.run_job_now(job.id)

    assert job.status == "done", job.error
    paragraph = store.load(project.id).sections[0].paragraphs[0]
    assert paragraph.timing_exact
    spoken = [paragraph.text[w.char_start : w.char_end] for w in paragraph.words]
    assert spoken == ["The", "keeper", "climbed", "the", "stairs", "slowly"]
    starts = [w.start for w in paragraph.words]
    assert starts == sorted(starts)


def test_friendly_errors():
    from abogen.studio.generator import friendly_error

    assert "internet connection" in friendly_error(RuntimeError("Failed to create Kokoro engine: 403 Forbidden"))
    assert "Use GPU" in friendly_error(RuntimeError("CUDA out of memory. Tried to allocate"))
    assert friendly_error(ValueError("something else")) == "something else"
    assert friendly_error(KeyError()) == "KeyError"
