import json
from types import SimpleNamespace

import pytest

from abogen.llm_client import LLMConfiguration
from abogen.studio.assistant import AssistantError, parse_reply, propose_edits
from abogen.webui.app import create_app

PARAGRAPHS = [
    {"id": "p_1", "text": "It was a dark and stormy night."},
    {"id": "p_2", "text": "The rain fell in torrents."},
]
CONFIG = LLMConfiguration(base_url="http://localhost:11434/v1", api_key="", model="test-model")


def test_parse_reply_keeps_only_real_changes():
    content = "```json\n" + json.dumps(
        {
            "summary": "Tightened the opening.",
            "edits": [
                {"paragraph_id": "p_2", "new_text": "Rain fell in torrents."},
                {"paragraph_id": "p_1", "new_text": "It was a dark and stormy night."},
                {"paragraph_id": "p_unknown", "new_text": "Invented."},
            ],
        }
    ) + "\n```"

    result = parse_reply(content, PARAGRAPHS)

    assert result["summary"] == "Tightened the opening."
    assert result["edits"] == [
        {"paragraph_id": "p_2", "old_text": "The rain fell in torrents.", "new_text": "Rain fell in torrents."}
    ]


def test_parse_reply_finds_json_inside_prose():
    content = 'Sure! Here you go: {"summary": "", "edits": [{"id": "p_1", "text": ""}]} Hope that helps.'

    result = parse_reply(content, PARAGRAPHS)

    assert result["edits"][0]["paragraph_id"] == "p_1"
    assert result["edits"][0]["new_text"] == ""


def test_parse_reply_rejects_garbage():
    with pytest.raises(AssistantError):
        parse_reply("I cannot help with that.", PARAGRAPHS)


def test_propose_edits_sends_instruction_and_paragraphs():
    seen = {}

    def complete(configuration, *, system_message, user_message, temperature):
        seen["user"] = json.loads(user_message)
        return SimpleNamespace(content=json.dumps({"summary": "ok", "edits": []}))

    result = propose_edits("Make it shorter", PARAGRAPHS, title="Book", configuration=CONFIG, complete=complete)

    assert result == {"summary": "ok", "edits": [], "model": "test-model"}
    assert seen["user"]["instruction"] == "Make it shorter"
    assert [p["id"] for p in seen["user"]["paragraphs"]] == ["p_1", "p_2"]


def test_propose_edits_requires_configuration_and_limits_size():
    empty = LLMConfiguration(base_url="", api_key="", model="")
    with pytest.raises(AssistantError, match="Settings"):
        propose_edits("Fix", PARAGRAPHS, configuration=empty, complete=lambda *a, **k: None)
    with pytest.raises(AssistantError, match="fewer"):
        propose_edits("Fix", [{"id": "p", "text": "x" * 30000}], configuration=CONFIG, complete=lambda *a, **k: None)


@pytest.fixture
def client(tmp_path):
    def complete(configuration, *, system_message, user_message, temperature):
        paragraphs = json.loads(user_message)["paragraphs"]
        edits = [
            {"paragraph_id": p["id"], "new_text": p["text"].replace("quiet", "silent")}
            for p in paragraphs
        ]
        return SimpleNamespace(content=json.dumps({"summary": "Swapped a word.", "edits": edits}))

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "OUTPUT_FOLDER": str(tmp_path / "output"),
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
            "STUDIO_ROOT": str(tmp_path / "studio"),
            "STUDIO_LLM_CONFIGURATION": CONFIG,
            "STUDIO_LLM_COMPLETE": complete,
        }
    )
    with app.test_client() as client:
        yield client


def _make_project(client):
    from io import BytesIO

    response = client.post(
        "/editor/upload",
        data={"source_file": (BytesIO(b"A quiet morning.\n\nA loud evening."), "story.txt")},
        content_type="multipart/form-data",
    )
    return response.headers["Location"].rstrip("/").split("/")[-1]


def test_assistant_endpoint_suggests_and_applies_edits(client):
    project_id = _make_project(client)
    project = client.get(f"/editor/api/projects/{project_id}").get_json()
    section = project["sections"][0]

    assert client.get("/editor/api/assistant/status").get_json() == {"configured": True, "model": "test-model"}

    result = client.post(
        f"/editor/api/projects/{project_id}/assistant",
        json={"instruction": "Use a stronger word", "section_ids": [section["id"]]},
    ).get_json()
    assert result["summary"] == "Swapped a word."
    assert len(result["edits"]) == 1
    edit = result["edits"][0]
    assert edit["new_text"] == "A silent morning."

    applied = client.put(
        f"/editor/api/projects/{project_id}/paragraphs/{edit['paragraph_id']}",
        json={"text": edit["new_text"], "expected_text": edit["old_text"]},
    ).get_json()
    assert [p["text"] for p in applied["paragraphs"]] == ["A silent morning.", "A loud evening."]

    # Applying the same suggestion again is refused because the text changed.
    again = client.put(
        f"/editor/api/projects/{project_id}/paragraphs/{edit['paragraph_id']}",
        json={"text": "Other.", "expected_text": edit["old_text"]},
    )
    assert again.status_code == 409


def test_assistant_endpoint_reports_errors(client):
    project_id = _make_project(client)
    response = client.post(f"/editor/api/projects/{project_id}/assistant", json={"instruction": ""})
    assert response.status_code == 400
    assert "instruction" in response.get_json()["error"]
