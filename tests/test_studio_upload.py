"""Uploading files into the editor: titles, file names and PDF paragraphs."""

import io

import pytest

docx = pytest.importorskip("docx")

from abogen.studio.store import pick_title  # noqa: E402
from abogen.webui.app import create_app  # noqa: E402


@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "OUTPUT_FOLDER": str(tmp_path / "output"),
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
            "STUDIO_ROOT": str(tmp_path / "studio"),
        }
    )
    with app.test_client() as client:
        yield client


def _upload(client, data, name):
    response = client.post(
        "/editor/upload",
        data={"source_file": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
    )
    location = response.headers.get("Location", "")
    assert response.status_code == 302 and "error=" not in location, location
    project_id = location.rstrip("/").split("/")[-1]
    return client.get(f"/editor/api/projects/{project_id}").get_json()


@pytest.mark.parametrize(
    "candidate, filename, expected",
    [
        ("My Novel", "draft.docx", "My Novel"),
        ("", "draft_two.docx", "draft two"),
        ("about:blank", "book.pdf", "book"),
        ("Word Document", "legacy.doc", "legacy"),
        ("Microsoft Word - final.docx", "final.docx", "final"),
        ("0123456789abcdef0123456789abcdef_draft", "draft.docx", "draft"),
        (None, "", "Untitled"),
    ],
)
def test_pick_title(candidate, filename, expected):
    assert pick_title(candidate, filename) == expected


def test_untitled_file_uses_its_own_name(client):
    project = _upload(client, b"First paragraph.\n\nSecond paragraph.", "Café Story.txt")
    assert project["title"] == "Café Story"
    assert project["sections"][0]["title"] == "Café Story"
    assert project["source_filename"] == "Café Story.txt"


def test_file_name_in_another_script_is_accepted(client):
    project = _upload(client, "第一段。\n\n第二段。".encode("utf-8"), "小说.txt")
    assert project["title"] == "小说"
    assert len(project["sections"][0]["paragraphs"]) == 2


def test_empty_file_opens_with_room_to_type(client):
    project = _upload(client, b"", "blank.txt")
    assert project["title"] == "blank"
    assert project["sections"][0]["paragraphs"] == []


def test_pdf_pages_are_split_into_paragraphs(client):
    fitz = pytest.importorskip("fitz")
    document = fitz.open()
    for number in (1, 2):
        page = document.new_page()
        page.insert_textbox(
            fitz.Rect(72, 72, 520, 200),
            f"Page {number} opens here and the first paragraph runs long enough to wrap "
            "onto a sec-\nond line of text.",
            fontsize=11,
        )
        page.insert_textbox(fitz.Rect(72, 260, 520, 360), f"A second paragraph on page {number}.", fontsize=11)
        page.insert_textbox(fitz.Rect(280, 780, 340, 800), str(number), fontsize=9)
    data = document.tobytes()
    document.close()

    project = _upload(client, data, "manuscript.pdf")

    assert project["page_source"] == "source" and project["page_count"] == 2
    pages = [[p["text"] for p in s["paragraphs"]] for s in project["sections"]]
    assert len(pages) == 2 and all(len(texts) == 2 for texts in pages)
    assert "second line" in pages[0][0] and "\n" not in pages[0][0]
    assert pages[1][1] == "A second paragraph on page 2."
