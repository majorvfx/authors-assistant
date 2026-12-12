"""Editor: upload a manuscript, edit it, listen with word highlighting."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from werkzeug.utils import secure_filename

from abogen.studio import StudioStore, VoiceSettings
from abogen.studio.generator import StudioGenerator
from abogen.studio.models import Section, StudioProject

logger = logging.getLogger(__name__)

studio_bp = Blueprint("studio", __name__)

ALLOWED_SUFFIXES = {".txt", ".md", ".markdown", ".pdf", ".epub", ".docx", ".doc"}


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------


def get_store() -> StudioStore:
    store = current_app.extensions.get("studio_store")
    if store is None:
        root = current_app.config.get("STUDIO_ROOT")
        store = StudioStore(Path(root) if root else None)
        current_app.extensions["studio_store"] = store
    return store


def get_generator() -> StudioGenerator:
    generator = current_app.extensions.get("studio_generator")
    if generator is None:
        factory = current_app.config.get("STUDIO_BACKEND_FACTORY")
        if factory is None:
            generator = StudioGenerator(get_store())
        else:
            generator = StudioGenerator(get_store(), backend_factory=factory)
        current_app.extensions["studio_generator"] = generator
    return generator


def _load_or_404(project_id: str) -> StudioProject:
    try:
        return get_store().load(project_id)
    except KeyError:
        abort(404)


def _section_ids_arg() -> Optional[List[str]]:
    raw = request.args.get("sections", "").strip()
    if not raw:
        return None
    return [part for part in raw.split(",") if part]


def _pages_value(raw: Any) -> Optional[tuple]:
    """Parse "3-7", "5", or [3, 7] into an inclusive (first, last) range."""
    if raw is None or raw == "":
        return None
    try:
        if isinstance(raw, (list, tuple)):
            first, last = int(raw[0]), int(raw[-1])
        else:
            text = str(raw).strip()
            if "-" in text:
                a, b = text.split("-", 1)
                first, last = int(a), int(b)
            else:
                first = last = int(text)
    except (TypeError, ValueError, IndexError):
        return None
    if first > last:
        first, last = last, first
    return (max(1, first), max(1, last))


def _pages_arg() -> Optional[tuple]:
    return _pages_value(request.args.get("pages"))


def _paragraph_payload(project: StudioProject, section: Section) -> List[Dict[str, Any]]:
    return [
        {
            "id": p.id,
            "text": p.text,
            "status": p.status(project.voice),
            "page": p.page,
            "recorded_text": p.audio_text if p.audio_file else None,
        }
        for p in section.paragraphs
    ]


def _project_payload(project: StudioProject) -> Dict[str, Any]:
    return {
        "id": project.id,
        "title": project.title,
        "source_filename": project.source_filename,
        "section_label": project.section_label,
        "page_count": project.page_count,
        "page_source": project.page_source,
        "voice": {
            "tts_provider": project.voice.tts_provider,
            "language": project.voice.language,
            "voice": project.voice.voice,
            "speed": project.voice.speed,
            "use_gpu": project.voice.use_gpu,
        },
        "sections": [
            {
                "id": section.id,
                "title": section.title,
                "paragraphs": _paragraph_payload(project, section),
            }
            for section in project.sections
        ],
        "summary": get_store().summary(project),
        "revision": get_store().revision(project.id),
    }


def _voice_options() -> Dict[str, Any]:
    from abogen.constants import LANGUAGE_DESCRIPTIONS

    voices: Dict[str, List[str]] = {}
    for provider in ("kokoro", "supertonic"):
        try:
            from abogen.tts_plugin.utils import get_voices

            voices[provider] = list(get_voices(provider))
        except Exception:
            logger.debug("Could not list voices for %s", provider, exc_info=True)
            voices[provider] = []
    return {
        "languages": {lang.value: label for lang, label in LANGUAGE_DESCRIPTIONS.items()},
        "voices": voices,
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def _agent_command() -> str:
    """Full path of the MCP server command, for the agent setup help."""
    import shutil
    import sys

    found = shutil.which("authors-assistant-mcp")
    if found:
        return found
    scripts = Path(sys.executable).parent
    name = "authors-assistant-mcp.exe" if sys.platform.startswith("win") else "authors-assistant-mcp"
    return str(scripts / name)


@studio_bp.get("/")
def studio_index():
    import json

    command = _agent_command()
    config = {"mcpServers": {"authors-assistant": {"command": command}}}
    return render_template(
        "studio_index.html",
        projects=get_store().list_projects(),
        error=request.args.get("error"),
        agent_command=command,
        agent_config=json.dumps(config, indent=2),
    )


@studio_bp.post("/upload")
def studio_upload():
    from abogen.domain.file_type import chapter_label, infer_file_type
    from abogen.text_extractor import extract_from_path

    file = request.files.get("source_file")
    if not file or not file.filename:
        return redirect(url_for("studio.studio_index", error="Choose a file to upload."))
    # The original name (which may have accents or other scripts) is kept for
    # the title; the file itself is stored under a safe name.
    original_name = Path(file.filename.replace("\\", "/")).name.strip() or "upload.txt"
    suffix = Path(original_name).suffix.lower()
    safe_stem = Path(secure_filename(original_name)).stem
    filename = f"{safe_stem if safe_stem and safe_stem != suffix.lstrip('.') else 'document'}{suffix}"
    if suffix not in ALLOWED_SUFFIXES:
        return redirect(
            url_for(
                "studio.studio_index",
                error=f"{suffix or 'That file type'} isn't supported. Use .docx, .doc, .pdf, .epub, .md or .txt.",
            )
        )
    folder = Path(current_app.config.get("UPLOAD_FOLDER", "uploads")) / f"editor-{uuid.uuid4().hex}"
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / filename
    file.save(stored)
    try:
        extraction = extract_from_path(stored)
        if suffix == ".pdf":
            from abogen.studio.pdf_paragraphs import apply_pdf_paragraphs

            apply_pdf_paragraphs(extraction, stored)
        label = chapter_label(infer_file_type(stored))
        if suffix in {".docx", ".doc"}:
            label = "pages" if all(c.title.startswith("Page ") for c in extraction.chapters) else "chapters"
        voice = VoiceSettings(
            language=request.form.get("language") or VoiceSettings().language,
            voice=request.form.get("voice") or VoiceSettings().voice,
            use_gpu=request.form.get("use_gpu", "on") == "on",
        )
        project = get_store().create_from_extraction(
            extraction,
            source_filename=original_name,
            stored_name=stored.stem,
            section_label=label,
            voice=voice,
            source_path=stored,
        )
    except ValueError as exc:
        return redirect(url_for("studio.studio_index", error=str(exc)))
    except Exception as exc:
        logger.exception("Editor upload failed")
        return redirect(url_for("studio.studio_index", error=f"Could not read that file: {exc}"))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return redirect(url_for("studio.studio_editor", project_id=project.id))


@studio_bp.get("/<project_id>")
def studio_editor(project_id: str):
    project = _load_or_404(project_id)
    return render_template(
        "studio_editor.html",
        project=project,
        options=_voice_options(),
    )


# ---------------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------------


@studio_bp.get("/api/projects")
def api_list_projects():
    return jsonify({"projects": get_store().list_projects()})


@studio_bp.get("/api/projects/<project_id>")
def api_get_project(project_id: str):
    return jsonify(_project_payload(_load_or_404(project_id)))


@studio_bp.get("/api/projects/<project_id>/version")
def api_project_version(project_id: str):
    """Cheap check for open editors: has the project changed, and is any
    recording running (perhaps started from another window or an agent)?"""
    store = get_store()
    try:
        exists = (store.project_dir(project_id) / "project.json").exists()
    except KeyError:
        exists = False
    if not exists:
        abort(404)
    active = [
        job
        for job in get_generator().jobs_for(project_id)
        if job.status in ("queued", "running")
    ]
    active.sort(key=lambda job: job.created_at)
    return jsonify(
        {
            "revision": store.revision(project_id),
            "job": active[-1].to_dict() if active else None,
        }
    )


@studio_bp.delete("/api/projects/<project_id>")
def api_delete_project(project_id: str):
    _load_or_404(project_id)
    generator = get_generator()
    for job in generator.jobs_for(project_id):
        if job.status in ("queued", "running"):
            generator.cancel(job.id)
    get_store().delete(project_id)
    return jsonify({"deleted": project_id})


@studio_bp.put("/api/projects/<project_id>/sections/<section_id>")
def api_update_section(project_id: str, section_id: str):
    payload = request.get_json(silent=True) or {}
    text = payload.get("text")
    if not isinstance(text, str):
        return jsonify({"error": "text is required"}), 400
    store = get_store()
    _load_or_404(project_id)
    with store.editing(project_id) as project:
        try:
            changes = store.update_section_text(project, section_id, text)
            section = project.section(section_id)
        except KeyError:
            abort(404)
        if isinstance(payload.get("title"), str) and payload["title"].strip():
            section.title = payload["title"].strip()
        paragraphs = _paragraph_payload(project, section)
    return jsonify(
        {"changes": changes, "paragraphs": paragraphs, "revision": store.revision(project_id)}
    )


@studio_bp.put("/api/projects/<project_id>/voice")
def api_update_voice(project_id: str):
    payload = request.get_json(silent=True) or {}
    store = get_store()
    _load_or_404(project_id)
    with store.editing(project_id) as project:
        current = project.voice
        try:
            voice = VoiceSettings(
                tts_provider=str(payload.get("tts_provider", current.tts_provider)),
                language=str(payload.get("language", current.language)),
                voice=str(payload.get("voice", current.voice)),
                speed=min(2.0, max(0.5, float(payload.get("speed", current.speed)))),
                use_gpu=bool(payload.get("use_gpu", current.use_gpu)),
            )
        except (TypeError, ValueError):
            return jsonify({"error": "invalid voice settings"}), 400
        store.set_voice(project, voice)
        result = _project_payload(project)
    return jsonify(result)


@studio_bp.post("/api/projects/<project_id>/generate")
def api_generate(project_id: str):
    payload = request.get_json(silent=True) or {}
    _load_or_404(project_id)
    section_ids = payload.get("section_ids")
    paragraph_ids = payload.get("paragraph_ids")
    job = get_generator().submit(
        project_id,
        section_ids=section_ids if isinstance(section_ids, list) else None,
        paragraph_ids=paragraph_ids if isinstance(paragraph_ids, list) else None,
        only_needed=bool(payload.get("only_needed", True)),
        pages=_pages_value(payload.get("pages")),
    )
    return jsonify(job.to_dict()), 202


@studio_bp.get("/api/projects/<project_id>/jobs")
def api_jobs(project_id: str):
    jobs = get_generator().jobs_for(project_id)
    return jsonify({"jobs": [job.to_dict() for job in jobs]})


@studio_bp.get("/api/projects/<project_id>/jobs/<job_id>")
def api_job(project_id: str, job_id: str):
    try:
        job = get_generator().get(job_id)
    except KeyError:
        abort(404)
    if job.project_id != project_id:
        abort(404)
    return jsonify(job.to_dict())


@studio_bp.post("/api/projects/<project_id>/jobs/<job_id>/cancel")
def api_cancel_job(project_id: str, job_id: str):
    try:
        job = get_generator().cancel(job_id)
    except KeyError:
        abort(404)
    return jsonify(job.to_dict())


@studio_bp.get("/api/projects/<project_id>/timeline")
def api_timeline(project_id: str):
    project = _load_or_404(project_id)
    return jsonify(get_store().timeline(project, _section_ids_arg(), pages=_pages_arg()))


@studio_bp.get("/api/projects/<project_id>/mix.wav")
def api_mix(project_id: str):
    project = _load_or_404(project_id)
    path = get_store().render_mix(project, _section_ids_arg(), pages=_pages_arg())
    if path is None:
        return jsonify({"error": "No audio has been generated yet"}), 404
    response = send_file(path, mimetype="audio/wav", conditional=True)
    response.headers["Cache-Control"] = "no-cache"
    return response


@studio_bp.get("/api/projects/<project_id>/peaks")
def api_peaks(project_id: str):
    project = _load_or_404(project_id)
    store = get_store()
    path = store.render_mix(project, _section_ids_arg(), pages=_pages_arg())
    if path is None:
        return jsonify({"duration": 0.0, "peaks": []})
    return jsonify(store.peaks(path))


@studio_bp.get("/api/projects/<project_id>/audio/<paragraph_id>.wav")
def api_paragraph_audio(project_id: str, paragraph_id: str):
    project = _load_or_404(project_id)
    try:
        _, paragraph = project.find_paragraph(paragraph_id)
    except KeyError:
        abort(404)
    path = get_store().audio_path(project, paragraph)
    if path is None or not path.exists():
        abort(404)
    return send_file(path, mimetype="audio/wav", conditional=True)


@studio_bp.get("/api/projects/<project_id>/export/audio")
def api_export_audio(project_id: str):
    from abogen.studio.export import AUDIO_FORMATS, ExportError, export_audio

    project = _load_or_404(project_id)
    fmt = request.args.get("format", "mp3").lower()
    if fmt not in AUDIO_FORMATS:
        return jsonify({"error": f"Unsupported audio format: {fmt}"}), 400
    try:
        path = export_audio(get_store(), project, fmt, _section_ids_arg(), pages=_pages_arg())
    except ExportError as exc:
        return jsonify({"error": str(exc)}), 409
    return send_file(
        path,
        mimetype=AUDIO_FORMATS[fmt]["mime"],
        as_attachment=True,
        download_name=path.name,
    )


@studio_bp.get("/api/projects/<project_id>/export/document")
def api_export_document(project_id: str):
    import io

    from abogen.studio.export import DOCUMENT_FORMATS, ExportError, export_document, safe_stem

    project = _load_or_404(project_id)
    fmt = request.args.get("format", "docx").lower()
    if fmt not in DOCUMENT_FORMATS:
        return jsonify({"error": f"Unsupported document format: {fmt}"}), 400
    try:
        data = export_document(project, fmt, _section_ids_arg(), pages=_pages_arg())
    except ExportError as exc:
        return jsonify({"error": str(exc)}), 400
    return send_file(
        io.BytesIO(data),
        mimetype=DOCUMENT_FORMATS[fmt],
        as_attachment=True,
        download_name=f"{safe_stem(project.title)}.{fmt}",
    )


# ---------------------------------------------------------------------------
# Paragraph edits and the AI assistant
# ---------------------------------------------------------------------------


@studio_bp.put("/api/projects/<project_id>/paragraphs/<paragraph_id>")
def api_update_paragraph(project_id: str, paragraph_id: str):
    """Replace one paragraph. With ``expected_text`` the edit is refused if
    the paragraph changed since (for example, an assistant suggestion that is
    accepted after the author kept typing)."""
    payload = request.get_json(silent=True) or {}
    text = payload.get("text")
    if not isinstance(text, str):
        return jsonify({"error": "text is required"}), 400
    store = get_store()
    _load_or_404(project_id)
    with store.editing(project_id) as project:
        try:
            section, paragraph = project.find_paragraph(paragraph_id)
        except KeyError:
            abort(404)
        expected = payload.get("expected_text")
        if isinstance(expected, str) and expected.strip() != paragraph.text.strip():
            return jsonify({"error": "This paragraph changed since the suggestion was made."}), 409
        changes = store.update_paragraph_text(project, paragraph_id, text)
        paragraphs = _paragraph_payload(project, section)
    return jsonify(
        {
            "section_id": section.id,
            "changes": changes,
            "paragraphs": paragraphs,
            "revision": store.revision(project_id),
        }
    )


@studio_bp.get("/api/assistant/status")
def api_assistant_status():
    from abogen.studio.assistant import assistant_status

    if current_app.config.get("STUDIO_LLM_CONFIGURATION") is not None:
        config = current_app.config["STUDIO_LLM_CONFIGURATION"]
        return jsonify({"configured": config.is_configured(), "model": config.model})
    try:
        status = assistant_status()
    except Exception:
        logger.exception("Could not read assistant settings")
        status = {"configured": False, "model": ""}
    status.pop("base_url", None)
    return jsonify(status)


@studio_bp.post("/api/projects/<project_id>/assistant")
def api_assistant(project_id: str):
    from abogen.studio.assistant import AssistantError, propose_edits

    project = _load_or_404(project_id)
    payload = request.get_json(silent=True) or {}
    paragraph_ids = payload.get("paragraph_ids")
    section_ids = payload.get("section_ids")
    wanted = set(paragraph_ids) if isinstance(paragraph_ids, list) and paragraph_ids else None
    sections = section_ids if isinstance(section_ids, list) and section_ids else None
    pages = None if wanted else _pages_value(payload.get("pages"))
    paragraphs = [
        {"id": p.id, "text": p.text}
        for _section, p in project.iter_paragraphs(None if wanted else sections, pages)
        if wanted is None or p.id in wanted
    ]
    try:
        result = propose_edits(
            str(payload.get("instruction") or ""),
            paragraphs,
            title=project.title,
            configuration=current_app.config.get("STUDIO_LLM_CONFIGURATION"),
            complete=current_app.config.get("STUDIO_LLM_COMPLETE"),
        )
    except AssistantError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # pragma: no cover - network and model failures
        logger.exception("Assistant request failed")
        return jsonify({"error": f"The AI request failed: {exc}"}), 502
    result["paragraph_count"] = len(paragraphs)
    return jsonify(result)


# ---------------------------------------------------------------- storage
def _storage_dirs() -> Dict[str, Optional[Path]]:
    uploads = current_app.config.get("UPLOAD_FOLDER")
    outputs = current_app.config.get("OUTPUT_FOLDER")
    return {
        "uploads": Path(uploads) if uploads else None,
        "outputs": Path(outputs) if outputs else None,
    }


def _is_local_request() -> bool:
    return (request.remote_addr or "") in {"127.0.0.1", "::1", "localhost"}


@studio_bp.get("/api/storage")
def api_storage():
    from abogen.studio.storage import storage_report

    generator = current_app.extensions.get("studio_generator")
    dirs = _storage_dirs()
    report = storage_report(
        get_store(),
        uploads=dirs["uploads"],
        outputs=dirs["outputs"],
        voice_loaded=bool(generator and generator.voice_loaded),
    )
    report["can_open"] = _is_local_request()
    report["busy"] = generator.busy_project_ids() if generator else []
    return jsonify(report)


@studio_bp.post("/api/storage/clear")
def api_storage_clear():
    from abogen.studio.storage import clear_cache, clear_exports

    what = (request.get_json(silent=True) or {}).get("what")
    generator = current_app.extensions.get("studio_generator")
    busy = generator.busy_project_ids() if generator else []
    if what == "cache":
        result = clear_cache(get_store(), uploads=_storage_dirs()["uploads"], busy_projects=busy)
    elif what == "exports":
        result = clear_exports(get_store(), busy_projects=busy)
    else:
        return jsonify({"error": "what must be 'cache' or 'exports'"}), 400
    result["skipped_busy"] = busy
    return jsonify(result)


@studio_bp.post("/api/storage/open")
def api_storage_open():
    from abogen.studio.storage import model_cache_dir, open_folder

    if not _is_local_request():
        return jsonify({"error": "Folders can only be opened on the computer running the app."}), 403
    data = request.get_json(silent=True) or {}
    key = data.get("key")
    store = get_store()
    dirs = _storage_dirs()
    targets: Dict[str, Optional[Path]] = {
        "documents": store.root,
        "models": model_cache_dir(),
        "uploads": dirs["uploads"],
        "outputs": dirs["outputs"],
    }
    if key == "project":
        project_id = str(data.get("project_id") or "")
        if not project_id or project_id not in {p.name for p in store.root.iterdir() if p.is_dir()}:
            return jsonify({"error": "unknown document"}), 404
        path: Optional[Path] = store.project_dir(project_id)
    else:
        path = targets.get(key)
    if path is None:
        return jsonify({"error": "unknown folder"}), 400
    try:
        open_folder(path)
    except Exception as exc:
        return jsonify({"error": f"Could not open the folder: {exc}", "path": str(path)}), 500
    return jsonify({"opened": str(path)})


@studio_bp.post("/api/storage/unload-voice")
def api_storage_unload_voice():
    generator = current_app.extensions.get("studio_generator")
    if generator is None:
        return jsonify({"unloaded": True})
    if not generator.unload_voice():
        return jsonify({"error": "Rendering is in progress. Stop it first or wait until it finishes."}), 409
    return jsonify({"unloaded": True})


@studio_bp.get("/api/projects/<project_id>/storage")
def api_project_storage(project_id: str):
    from abogen.studio.storage import folder_size

    _load_or_404(project_id)
    directory = get_store().project_dir(project_id)
    return jsonify({
        "total": folder_size(directory),
        "audio": folder_size(directory / "audio"),
        "exports": folder_size(directory / "exports"),
    })
