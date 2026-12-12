import json
import time
import os
from pathlib import Path

import numpy as np
import pytest

from abogen.studio import StudioStore
from abogen.studio import storage


def _old(path: Path):
    past = time.time() - 3600
    os.utime(path, (past, past))


@pytest.fixture
def store(tmp_path):
    return StudioStore(tmp_path / "studio")


def _project(store):
    project = store.create_project("Book", [("Chapter", "One.\n\nTwo.")])
    paragraph = project.sections[0].paragraphs[0]
    store.set_paragraph_audio(project, paragraph.id, np.zeros(2400, dtype=np.float32), 24000, [], exact=False)
    store.save(project)
    return project


def test_report_measures_documents_and_locations(store, tmp_path):
    project = _project(store)
    uploads = tmp_path / "uploads"
    (uploads / "editor-x").mkdir(parents=True)
    (uploads / "editor-x" / "a.docx").write_bytes(b"x" * 1000)
    report = storage.storage_report(store, uploads=uploads, outputs=tmp_path / "out", voice_loaded=True)
    doc = report["projects"][0]
    assert doc["id"] == project.id and doc["title"] == "Book"
    assert doc["parts"]["audio"] > 4000
    keys = {loc["key"]: loc for loc in report["locations"]}
    assert keys["uploads"]["size"] == 1000
    assert report["totals"]["clearable_cache"] == 1000
    assert report["memory"]["voice_loaded"] is True


def test_clear_cache_keeps_audio_in_use(store, tmp_path):
    project = _project(store)
    directory = store.project_dir(project.id)
    used = next((directory / "audio").iterdir())
    orphan = directory / "audio" / "old_clip.wav"
    orphan.write_bytes(b"x" * 500)
    fresh_orphan = directory / "audio" / "being_written.wav"
    fresh_orphan.write_bytes(b"x" * 10)
    (directory / "cache").mkdir()
    (directory / "cache" / "mix_1.wav").write_bytes(b"x" * 700)
    for p in (orphan, used):
        _old(p)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    leftover = uploads / "editor-old"
    leftover.mkdir()
    (leftover / "f.docx").write_bytes(b"x" * 100)
    _old(leftover)

    result = storage.clear_cache(store, uploads=uploads)
    assert result["freed"] == 500 + 700 + 100
    assert used.exists() and fresh_orphan.exists()
    assert not orphan.exists() and not (directory / "cache").exists() and not leftover.exists()


def test_clear_skips_busy_documents_and_clears_exports(store):
    project = _project(store)
    exports = store.project_dir(project.id) / "exports"
    exports.mkdir()
    (exports / "Book.mp3").write_bytes(b"x" * 300)
    assert storage.clear_exports(store, busy_projects=[project.id])["freed"] == 0
    assert storage.clear_exports(store)["freed"] == 300
    assert not exports.exists()


def test_open_folder_uses_the_platform_file_browser(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(storage.sys, "platform", "linux")
    storage.open_folder(tmp_path / "new", runner=lambda args: calls.append(args))
    assert calls == [["xdg-open", str(tmp_path / "new")]]
    assert (tmp_path / "new").is_dir()


def test_storage_api(tmp_path):
    from abogen.webui.app import create_app

    app = create_app({
        "TESTING": True, "SECRET_KEY": "t",
        "OUTPUT_FOLDER": str(tmp_path / "out"), "UPLOAD_FOLDER": str(tmp_path / "up"),
        "STUDIO_ROOT": str(tmp_path / "studio"),
    })
    client = app.test_client()
    data = client.get("/editor/api/storage").get_json()
    assert {"locations", "projects", "totals", "memory", "can_open"} <= set(data)
    assert client.post("/editor/api/storage/clear", json={"what": "nope"}).status_code == 400
    assert client.post("/editor/api/storage/clear", json={"what": "cache"}).get_json()["freed"] == 0
    assert client.post("/editor/api/storage/open", json={"key": "nope"}, environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403
    assert client.post("/editor/api/storage/unload-voice").get_json() == {"unloaded": True}
    page = client.get("/settings/").get_data(as_text=True) if client.get("/settings/").status_code == 200 else client.get("/settings").get_data(as_text=True)
    assert 'data-storage-panel="full"' in page
    assert 'data-storage-panel="compact"' in client.get("/editor/").get_data(as_text=True)


def test_generator_unloads_voice_unless_rendering(store):
    from abogen.studio.generator import StudioGenerator

    class Backend:
        loaded = True
        def unload(self):
            Backend.loaded = False
        def synthesize(self, texts, voice):
            return iter(())

    generator = StudioGenerator(store, Backend, autostart=False)
    assert generator.voice_loaded is False
    generator._backend_instance()
    assert generator.voice_loaded is True
    project = _project(store)
    job = generator.submit(project.id, only_needed=True)
    assert generator.busy_project_ids() == [project.id]
    assert generator.unload_voice() is False
    generator.cancel(job.id)
    assert generator.unload_voice() is True
    assert generator.voice_loaded is False
