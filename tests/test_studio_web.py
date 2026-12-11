"""Editor (studio) generation and web API, with a fake TTS backend."""

import io
import time

import numpy as np
import pytest

docx = pytest.importorskip("docx")

from abogen.studio import StudioStore  # noqa: E402
from abogen.studio.generator import ParagraphAudio, StudioGenerator  # noqa: E402
from abogen.webui.app import create_app  # noqa: E402

RATE = 24000


class FakeBackend:
    """One second per word; tokens for every word, like Kokoro English."""

    def __init__(self, with_tokens=True):
        self.with_tokens = with_tokens
        self.calls = []

    def synthesize(self, texts, voice):
        self.calls.append(list(texts))
        for index, text in enumerate(texts):
            words = text.split()
            samples = np.full(len(words) * RATE // 10, 0.1, dtype=np.float32)
            tokens = []
            if self.with_tokens:
                for n, word in enumerate(words):
                    tokens.append((word.strip(".,"), n * 0.1, (n + 1) * 0.1))
            yield index, ParagraphAudio(samples, RATE, tokens)


@pytest.fixture
def store(tmp_path):
    return StudioStore(tmp_path / "studio")


def _project(store):
    return store.create_project(
        "Book",
        [("One", "Alpha beta gamma.\n\nDelta epsilon."), ("Two", "Zeta eta theta iota.")],
    )


def test_generator_creates_audio_and_word_timings(store):
    backend = FakeBackend()
    generator = StudioGenerator(store, backend_factory=lambda: backend, autostart=False)
    project = _project(store)

    job = generator.submit(project.id, section_ids=[project.sections[0].id])
    generator.run_job_now(job.id)

    assert job.status == "done" and job.done == 2
    project = store.load(project.id)
    first = project.sections[0].paragraphs[0]
    assert first.status(project.voice) == "ready"
    assert first.timing_exact
    assert [w.text for w in first.words] == ["Alpha", "beta", "gamma"]
    assert first.text[first.words[2].char_start : first.words[2].char_end] == "gamma"
    assert project.sections[1].paragraphs[0].status(project.voice) == "missing"


def test_regenerate_only_changed_paragraphs(store):
    backend = FakeBackend()
    generator = StudioGenerator(store, backend_factory=lambda: backend, autostart=False)
    project = _project(store)
    job = generator.submit(project.id)
    generator.run_job_now(job.id)
    assert job.done == 3

    with store.editing(project.id) as editable:
        store.update_section_text(
            editable, editable.sections[0].id, "Alpha beta gamma.\n\nDelta epsilon, revised."
        )

    job = generator.submit(project.id)
    generator.run_job_now(job.id)

    assert job.done == 1
    assert backend.calls[-1] == ["Delta epsilon, revised."]


def test_edit_during_generation_is_not_overwritten(store):
    project = _project(store)
    section_id = project.sections[0].id

    class EditingBackend(FakeBackend):
        def synthesize(self, texts, voice):
            with store.editing(project.id) as editable:
                store.update_section_text(editable, section_id, "Changed.\n\nDelta epsilon.")
            yield from super().synthesize(texts, voice)

    generator = StudioGenerator(store, backend_factory=EditingBackend, autostart=False)
    job = generator.submit(project.id, section_ids=[section_id])
    generator.run_job_now(job.id)

    project = store.load(project.id)
    assert job.done == 1 and job.skipped == 1
    assert project.sections[0].paragraphs[0].text == "Changed."
    assert project.sections[0].paragraphs[0].status(project.voice) == "missing"
    assert project.sections[0].paragraphs[1].status(project.voice) == "ready"


def test_engine_without_tokens_gets_proportional_timings(store):
    generator = StudioGenerator(store, backend_factory=lambda: FakeBackend(with_tokens=False), autostart=False)
    project = _project(store)
    job = generator.submit(project.id)
    generator.run_job_now(job.id)

    paragraph = store.load(project.id).sections[1].paragraphs[0]
    assert not paragraph.timing_exact
    assert len(paragraph.words) == 4
    assert paragraph.words[-1].end == pytest.approx(paragraph.duration)


@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "OUTPUT_FOLDER": str(tmp_path / "output"),
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
            "STUDIO_ROOT": str(tmp_path / "studio"),
            "STUDIO_BACKEND_FACTORY": FakeBackend,
        }
    )
    with app.test_client() as client:
        yield client


def _docx_bytes():
    document = docx.Document()
    document.add_heading("Chapter One", level=1)
    document.add_paragraph("It was a quiet morning.")
    document.add_paragraph("The birds were singing.")
    document.add_heading("Chapter Two", level=1)
    document.add_paragraph("Then the storm came.")
    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


def _wait_for(client, project_id, job_id):
    for _ in range(200):
        job = client.get(f"/editor/api/projects/{project_id}/jobs/{job_id}").get_json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_web_flow_upload_edit_generate_play(client):
    response = client.post(
        "/editor/upload",
        data={"source_file": (_docx_bytes(), "manuscript.docx"), "use_gpu": "on"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    project_id = response.headers["Location"].rstrip("/").split("/")[-1]

    assert client.get(f"/editor/{project_id}").status_code == 200
    assert b"manuscript" in client.get("/editor/").data

    project = client.get(f"/editor/api/projects/{project_id}").get_json()
    assert [s["title"] for s in project["sections"]] == ["Chapter One", "Chapter Two"]
    assert project["section_label"] == "chapters"
    first = project["sections"][0]

    job = client.post(
        f"/editor/api/projects/{project_id}/generate", json={"section_ids": [first["id"]]}
    ).get_json()
    job = _wait_for(client, project_id, job["id"])
    assert job["status"] == "done" and job["done"] == 3

    query = f"sections={first['id']}"
    timeline = client.get(f"/editor/api/projects/{project_id}/timeline?{query}").get_json()
    assert [p["status"] for p in timeline["paragraphs"]] == ["ready"] * 3
    assert timeline["paragraphs"][1]["start"] > timeline["paragraphs"][0]["end"]
    peaks = client.get(f"/editor/api/projects/{project_id}/peaks?{query}").get_json()
    assert peaks["duration"] == pytest.approx(timeline["duration"], abs=0.01)
    mix = client.get(f"/editor/api/projects/{project_id}/mix.wav?{query}")
    assert mix.status_code == 200 and mix.data[:4] == b"RIFF"

    # Edit one paragraph: only it becomes stale and is regenerated.
    text = "\n\n".join(p["text"] for p in first["paragraphs"]).replace("quiet", "loud")
    result = client.put(
        f"/editor/api/projects/{project_id}/sections/{first['id']}", json={"text": text}
    ).get_json()
    assert [p["status"] for p in result["paragraphs"]] == ["ready", "stale", "ready"]
    job = client.post(
        f"/editor/api/projects/{project_id}/generate", json={"section_ids": [first["id"]]}
    ).get_json()
    job = _wait_for(client, project_id, job["id"])
    assert job["done"] == 1

    # Changing the voice makes everything stale.
    voiced = client.put(
        f"/editor/api/projects/{project_id}/voice", json={"voice": "am_michael", "use_gpu": False}
    ).get_json()
    assert voiced["voice"]["use_gpu"] is False
    assert {p["status"] for p in voiced["sections"][0]["paragraphs"]} == {"stale"}


def test_upload_rejects_unknown_types(client):
    response = client.post(
        "/editor/upload",
        data={"source_file": (io.BytesIO(b"x"), "image.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    assert "error=" in response.headers["Location"]


def test_unknown_project_is_404(client):
    assert client.get("/editor/api/projects/proj_missing").status_code == 404
    assert client.get("/editor/api/projects/..%2F..").status_code == 404


def _generated_project(store, label="chapters"):
    generator = StudioGenerator(store, backend_factory=FakeBackend, autostart=False)
    project = store.create_project(
        "Export Book",
        [("Chapter One", "Chapter One\n\nAlpha beta gamma."), ("Chapter Two", "Delta epsilon zeta.")],
        section_label=label,
        metadata={"artist": "Jane Writer"},
    )
    job = generator.submit(project.id)
    generator.run_job_now(job.id)
    return store.load(project.id)


def test_chapter_marks_follow_sections(store):
    from abogen.studio.export import chapter_marks

    project = _generated_project(store)
    marks = chapter_marks(store, project, gap=0.5)

    assert [m["title"] for m in marks] == ["Chapter One", "Chapter Two"]
    assert marks[0]["start"] == 0.0
    assert marks[0]["end"] == marks[1]["start"]
    assert marks[1]["end"] == pytest.approx(store.timeline(project, gap=0.5)["duration"])


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("fmt", ["mp3", "m4b", "flac", "opus", "wav"])
def test_export_audio_formats(store, fmt):
    from abogen.studio.export import export_audio

    project = _generated_project(store)
    path = export_audio(store, project, fmt)

    assert path.exists() and path.stat().st_size > 0
    assert path.suffix == f".{fmt}"
    if fmt == "m4b":
        import json
        import subprocess

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_chapters", "-show_format", "-of", "json", str(path)],
            capture_output=True,
            check=True,
        )
        info = json.loads(probe.stdout)
        assert [c["tags"]["title"] for c in info["chapters"]] == ["Chapter One", "Chapter Two"]
        assert info["format"]["tags"]["title"] == "Export Book"


def test_export_document_formats(store, tmp_path):
    from abogen.studio.export import export_document
    from abogen.text_extractor import extract_from_path

    project = _generated_project(store)

    markdown = export_document(project, "md").decode("utf-8")
    assert markdown == "# Export Book\n\n## Chapter One\n\nAlpha beta gamma.\n\n## Chapter Two\n\nDelta epsilon zeta.\n"
    text = export_document(project, "txt").decode("utf-8")
    assert text.startswith("Chapter One\n\nAlpha beta gamma.")

    path = tmp_path / "round.docx"
    path.write_bytes(export_document(project, "docx"))
    again = extract_from_path(path)
    assert [c.title for c in again.chapters] == ["Chapter One", "Chapter Two"]
    assert again.metadata["artist"] == "Jane Writer"


def test_export_endpoints(client):
    response = client.post(
        "/editor/upload",
        data={"source_file": (_docx_bytes(), "manuscript.docx")},
        content_type="multipart/form-data",
    )
    project_id = response.headers["Location"].rstrip("/").split("/")[-1]

    assert client.get(f"/editor/api/projects/{project_id}/export/audio?format=wav").status_code == 409
    doc = client.get(f"/editor/api/projects/{project_id}/export/document?format=docx")
    assert doc.status_code == 200
    assert "attachment" in doc.headers["Content-Disposition"]
    assert client.get(f"/editor/api/projects/{project_id}/export/document?format=exe").status_code == 400

    job = client.post(f"/editor/api/projects/{project_id}/generate", json={}).get_json()
    _wait_for(client, project_id, job["id"])
    audio = client.get(f"/editor/api/projects/{project_id}/export/audio?format=wav")
    assert audio.status_code == 200 and audio.data[:4] == b"RIFF"
