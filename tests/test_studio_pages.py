"""Pages, page ranges and the recorded-text pane in the editor."""

import io
import time

import numpy as np
import pytest

docx = pytest.importorskip("docx")

from abogen.studio import StudioStore  # noqa: E402
from abogen.studio.export import export_document  # noqa: E402
from abogen.studio.generator import ParagraphAudio, StudioGenerator  # noqa: E402
from abogen.studio.models import WORDS_PER_PAGE  # noqa: E402
from abogen.webui.app import create_app  # noqa: E402
from abogen.webui.routes.studio import _pages_value  # noqa: E402

RATE = 24000


class FakeBackend:
    def synthesize(self, texts, voice):
        for index, text in enumerate(texts):
            words = text.split()
            samples = np.full(max(1, len(words)) * RATE // 10, 0.1, dtype=np.float32)
            tokens = [(w.strip(".,"), n * 0.1, (n + 1) * 0.1) for n, w in enumerate(words)]
            yield index, ParagraphAudio(samples, RATE, tokens)


@pytest.fixture
def store(tmp_path):
    return StudioStore(tmp_path / "studio")


def _words(count, word="word"):
    return " ".join([word] * count) + "."


def _long_project(store):
    # Paragraphs of 200 words: pages fall every 300 words.
    text = "\n\n".join(_words(200, f"w{i}") for i in range(5))
    return store.create_project("Long", [("Chapter One", text)])


def test_pages_are_estimated_from_word_count(store):
    project = _long_project(store)

    assert project.page_source == "estimated"
    assert [p.page for p in project.sections[0].paragraphs] == [1, 1, 2, 3, 3]
    assert project.page_count == 3
    assert WORDS_PER_PAGE == 300
    assert store.summary(project)["pages"] == 3


def test_pages_come_from_the_source_when_sections_are_pages(store):
    project = store.create_project(
        "Paged",
        [("Page 1", "One.\n\nTwo."), ("Page 2", "Three."), ("Page 4", "Four.")],
    )

    assert project.page_source == "source"
    assert [p.page for _, p in project.iter_paragraphs()] == [1, 1, 2, 4]
    assert project.page_count == 4


def test_pages_survive_a_reload(store):
    project = _long_project(store)

    loaded = store.load(project.id)

    assert [p.page for p in loaded.sections[0].paragraphs] == [1, 1, 2, 3, 3]
    assert loaded.page_source == "estimated"


def test_iter_paragraphs_filters_by_page_range(store):
    project = _long_project(store)

    on_page_two = [p.page for _, p in project.iter_paragraphs(pages=(2, 2))]
    two_and_three = [p.page for _, p in project.iter_paragraphs(pages=(2, 3))]

    assert on_page_two == [2]
    assert two_and_three == [2, 3, 3]


def test_new_paragraph_keeps_the_page_of_its_neighbour(store):
    project = _long_project(store)
    section = project.sections[0]
    texts = [p.text for p in section.paragraphs]
    texts.insert(3, "A brand new paragraph.")

    changes = store.update_section_text(project, section.id, "\n\n".join(texts))

    added = [p for p in section.paragraphs if p.id in changes["added"]]
    assert len(added) == 1 and added[0].page == 2


def test_recorded_text_is_what_the_audio_was_made_from(store):
    project = _long_project(store)
    generator = StudioGenerator(store, backend_factory=FakeBackend, autostart=False)
    job = generator.submit(project.id, pages=(2, 2))
    generator.run_job_now(job.id)
    assert job.status == "done" and job.done == 1

    project = store.load(project.id)
    recorded = [p for _, p in project.iter_paragraphs() if p.audio_file]
    assert [p.page for p in recorded] == [2]
    paragraph = recorded[0]
    original = paragraph.text

    with store.editing(project.id) as project:
        store.update_paragraph_text(project, paragraph.id, original.replace("w2", "changed", 1))

    project = store.load(project.id)
    paragraph = project.find_paragraph(paragraph.id)[1]
    assert paragraph.audio_text == original
    assert paragraph.status(project.voice) == "stale"
    timeline = store.timeline(project, pages=(2, 2))
    assert [e["recorded_text"] for e in timeline["paragraphs"]] == [original]
    assert all(e["page"] == 2 for e in timeline["paragraphs"])


def test_document_export_limited_to_pages(store):
    project = _long_project(store)

    text = export_document(project, "txt", pages=(2, 2)).decode("utf-8")

    assert "w2" in text and "w0" not in text and "w4" not in text


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("3-7", (3, 7)),
        ("5", (5, 5)),
        ([3, 7], (3, 7)),
        ("7-3", (3, 7)),
        ("0", (1, 1)),
        ("", None),
        (None, None),
        ("abc", None),
    ],
)
def test_pages_value(raw, expected):
    assert _pages_value(raw) == expected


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


def _paged_docx():
    document = docx.Document()
    document.add_paragraph("Page one text.")
    document.add_page_break()
    document.add_paragraph("Page two text.")
    document.add_page_break()
    document.add_paragraph("Page three text.")
    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


def test_web_page_range_generate_and_timeline(client):
    response = client.post(
        "/editor/upload",
        data={"source_file": (_paged_docx(), "paged.docx")},
        content_type="multipart/form-data",
    )
    project_id = response.headers["Location"].rstrip("/").split("/")[-1]
    project = client.get(f"/editor/api/projects/{project_id}").get_json()
    assert project["page_count"] == 3 and project["page_source"] == "source"
    first = project["sections"][0]["paragraphs"][0]
    assert first["page"] == 1 and first["recorded_text"] is None

    job = client.post(
        f"/editor/api/projects/{project_id}/generate", json={"pages": [2, 3]}
    ).get_json()
    for _ in range(200):
        job = client.get(f"/editor/api/projects/{project_id}/jobs/{job['id']}").get_json()
        if job["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.02)
    assert job["status"] == "done" and job["done"] == 2

    timeline = client.get(f"/editor/api/projects/{project_id}/timeline?pages=2-3").get_json()
    assert [e["page"] for e in timeline["paragraphs"]] == [2, 3]
    assert [e["recorded_text"] for e in timeline["paragraphs"]] == [
        "Page two text.",
        "Page three text.",
    ]
    whole = client.get(f"/editor/api/projects/{project_id}/timeline").get_json()
    assert [e["status"] for e in whole["paragraphs"]] == ["missing", "ready", "ready"]


def test_read_to_me_button_and_getting_started_guide(client):
    home = client.get("/editor/").get_data(as_text=True)
    assert "data-help-open" in home and 'id="aa-help"' in home and "help.js" in home
    response = client.post(
        "/editor/upload",
        data={"source_file": (_paged_docx(), "paged.docx")},
        content_type="multipart/form-data",
    )
    page = client.get(response.headers["Location"]).get_data(as_text=True)
    assert "▶ Read to Me" in page
    assert ">Record<" not in page
    assert 'id="player-voice"' in page and 'id="player-rate"' in page
    assert '<option value="0.25">0.25×</option>' in page and '<option value="3.0">3×</option>' in page
    for scene in ("upload", "choose", "read", "follow", "edit", "rerender", "export", "assistant", "agent", "keys"):
        assert f'id="aa-scene-{scene}"' in page
    assert client.get("/static/help.css").status_code == 200
    assert 'id="aa-loader-template"' in page and 'id="studio-render-progress"' in page
    for asset in ("loader.js", "loader.css"):
        assert client.get(f"/static/{asset}").status_code == 200
