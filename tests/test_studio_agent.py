"""The MCP server that lets outside agents work on editor documents."""

import asyncio
import io
import threading
import time

import numpy as np
import pytest

docx = pytest.importorskip("docx")
pytest.importorskip("mcp")

from werkzeug.serving import make_server  # noqa: E402

from abogen.studio.agent_server import (  # noqa: E402
    AgentTools,
    EditorClient,
    EditorError,
    create_server,
    find_chapter,
    parse_pages,
)
from abogen.studio.generator import ParagraphAudio  # noqa: E402
from abogen.webui.app import create_app  # noqa: E402

RATE = 24000


class FakeBackend:
    def synthesize(self, texts, voice):
        for index, text in enumerate(texts):
            words = text.split()
            samples = np.full(max(1, len(words)) * RATE // 10, 0.1, dtype=np.float32)
            tokens = [(w.strip(".,"), n * 0.1, (n + 1) * 0.1) for n, w in enumerate(words)]
            yield index, ParagraphAudio(samples, RATE, tokens)


@pytest.fixture
def running_app(tmp_path):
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
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield app, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


def _upload(app):
    document = docx.Document()
    document.add_heading("Chapter One", level=1)
    document.add_paragraph("Mara walked to the harbor at dawn.")
    document.add_paragraph("The gulls followed Mara along the pier.")
    document.add_heading("Chapter Two", level=1)
    document.add_paragraph("By noon the fog had lifted.")
    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    with app.test_client() as client:
        response = client.post(
            "/editor/upload",
            data={"source_file": (buffer, "novel.docx")},
            content_type="multipart/form-data",
        )
    return response.headers["Location"].rstrip("/").split("/")[-1]


def _wait(tools, document_id, job_id):
    for _ in range(300):
        status = tools.recording_status(document_id, job_id)
        if status["status"] in ("done", "failed", "cancelled"):
            return status
        time.sleep(0.02)
    raise AssertionError("recording did not finish")


def test_parse_pages():
    assert parse_pages(None) is None
    assert parse_pages(4) == (4, 4)
    assert parse_pages("3-7") == (3, 7)
    assert parse_pages("pages 9 to 2") == (2, 9)
    with pytest.raises(EditorError):
        parse_pages("soon")


def test_find_chapter():
    project = {
        "section_label": "chapters",
        "sections": [{"id": "s_a", "title": "Chapter One"}, {"id": "s_b", "title": "Chapter Two"}],
    }
    assert find_chapter(project, "s_b")["id"] == "s_b"
    assert find_chapter(project, "chapter one")["id"] == "s_a"
    assert find_chapter(project, "2")["id"] == "s_b"
    assert find_chapter(project, "Two")["id"] == "s_b"
    with pytest.raises(EditorError):
        find_chapter(project, "Chapter")  # ambiguous


def test_app_not_running_gives_a_clear_error():
    tools = AgentTools(EditorClient("http://127.0.0.1:9", timeout=1))
    with pytest.raises(EditorError, match="isn't running"):
        tools.list_documents()


def test_agent_reads_edits_records_and_exports(running_app, tmp_path):
    app, url = running_app
    document_id = _upload(app)
    tools = AgentTools(EditorClient(url))

    documents = tools.list_documents()["documents"]
    assert [d["document_id"] for d in documents] == [document_id]
    assert documents[0]["chapters"] == 2 and documents[0]["not_recorded"] == 5

    text = tools.read_document(document_id, chapter="Chapter One")
    assert [p["text"] for p in text["paragraphs"]] == [
        "Chapter One",
        "Mara walked to the harbor at dawn.",
        "The gulls followed Mara along the pier.",
    ]
    assert all(p["audio"] == "not recorded yet" for p in text["paragraphs"])

    job = tools.record_changes(document_id)
    assert job["paragraphs_to_record"] == 5
    assert _wait(tools, document_id, job["job_id"])["status"] == "done"

    renamed = tools.replace_text(document_id, "Mara", "Ilse")
    assert renamed["replacements"] == 2 and len(renamed["changed_paragraphs"]) == 2

    after = tools.read_document(document_id, pages="1")
    changed = [p for p in after["paragraphs"] if "recorded_text" in p]
    assert len(changed) == 2
    assert changed[0]["audio"] == "changed since recorded"
    assert "Mara" in changed[0]["recorded_text"] and "Ilse" in changed[0]["text"]

    target = after["paragraphs"][-1]
    edited = tools.edit_paragraph(
        document_id, target["paragraph_id"], "By noon the fog had lifted.\n\nThe sea was calm.",
        expected_text=target["text"],
    )
    assert len(edited["new_paragraphs"]) == 1
    with pytest.raises(EditorError, match="changed since"):
        tools.edit_paragraph(document_id, target["paragraph_id"], "x", expected_text="old text")

    job = tools.record_changes(document_id)
    assert job["paragraphs_to_record"] == 3  # two renamed, one new
    assert _wait(tools, document_id, job["job_id"])["recorded"] == 3
    assert tools.record_changes(document_id)["status"] == "done"  # nothing left

    saved = tools.export(document_id, "m4b", folder=str(tmp_path / "out"))
    assert saved["saved_to"].endswith("novel.m4b") and saved["bytes"] > 1000
    saved = tools.export(document_id, "txt", chapter="2", folder=str(tmp_path / "out"))
    text_out = open(saved["saved_to"], encoding="utf-8").read()
    assert "The sea was calm." in text_out and "Ilse" not in text_out
    with pytest.raises(EditorError):
        tools.export(document_id, "pdf")


def test_mcp_server_lists_and_calls_tools(running_app):
    from mcp import Client

    app, url = running_app
    document_id = _upload(app)
    server = create_server(EditorClient(url))

    async def run():
        async with Client(server) as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            documents = await client.call_tool("list_documents", {})
            bad = await client.call_tool("read_document", {"document_id": "nope"})
            return names, documents, bad

    names, documents, bad = asyncio.run(run())
    assert names == {
        "list_documents",
        "read_document",
        "edit_paragraph",
        "replace_text",
        "record_changes",
        "recording_status",
        "export",
    }
    assert not documents.is_error
    assert document_id in str(documents.structured_content)
    assert bad.is_error
