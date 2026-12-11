"""Connect outside AI agents to Author's Assistant.

This is a Model Context Protocol (MCP) server. Claude Desktop, Claude Code,
Cursor or any other MCP client can start it (``authors-assistant-mcp``) and
then read the author's documents, edit paragraphs and re-record audio.

It talks to the running Author's Assistant app over its local HTTP API, so
edits show up live in the open editor and recordings use the same voice
engine and queue. Start the app first.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

DEFAULT_URL = "http://127.0.0.1:8808"
URL_ENV = "AUTHORS_ASSISTANT_URL"
EXPORT_DIR_ENV = "AUTHORS_ASSISTANT_EXPORTS"

# Keep replies to the agent a manageable size. Larger documents are read a
# few pages at a time.
MAX_READ_CHARS = 40_000

AUDIO_FORMATS = ("mp3", "m4b", "wav", "flac", "opus")
DOCUMENT_FORMATS = ("docx", "md", "txt")

INSTRUCTIONS = """\
Author's Assistant is the author's manuscript editor. It reads documents aloud
with a local voice and highlights each word as it is spoken; the author edits
the text and re-records only what changed.

How to work with it:
1. list_documents to find the document, then read_document a few pages or one
   chapter at a time. Every paragraph has a stable id.
2. Change text with edit_paragraph (one paragraph) or replace_text (the same
   change everywhere). Edits appear immediately in the author's open editor.
   Keep the author's voice and change only what was asked.
3. record_changes re-records the paragraphs you changed (only those), and
   recording_status shows progress. Recording uses the author's computer and
   can take a while, so record once after a batch of edits.
4. export saves audio (mp3, m4b, wav, flac, opus) or text (docx, md, txt).
"""


class EditorError(Exception):
    """A request to the Author's Assistant app failed."""


class EditorClient:
    """Small client for the editor's JSON API."""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 60.0) -> None:
        self.base_url = (base_url or os.environ.get(URL_ENV) or DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        # The app runs locally; never send its traffic through a proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _url(self, path: str, query: Optional[Dict[str, Any]] = None) -> str:
        url = f"{self.base_url}/editor/api{path}"
        params = {k: v for k, v in (query or {}).items() if v not in (None, "")}
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return url

    def request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        raw: bool = False,
    ) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self._url(path, query), data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                payload = response.read()
                if raw:
                    return payload, dict(response.headers)
                return json.loads(payload or b"{}")
        except urllib.error.HTTPError as exc:
            message = exc.reason
            try:
                message = json.loads(exc.read() or b"{}").get("error") or message
            except (ValueError, AttributeError):
                pass
            if exc.code == 404:
                message = f"Not found: {message}" if message and message != "NOT FOUND" else "Not found."
            raise EditorError(str(message)) from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            raise EditorError(
                f"Author's Assistant isn't running at {self.base_url}. "
                "Ask the author to start it, then try again."
            ) from None

    # -- helpers --------------------------------------------------------
    def project(self, document_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/projects/{_clean_id(document_id)}")


def _clean_id(value: str) -> str:
    value = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise EditorError(f"{value!r} isn't a valid id.")
    return value


def parse_pages(pages: Union[str, int, None]) -> Optional[Tuple[int, int]]:
    """Accept 5, "5", "3-7" or "3 to 7"; return an inclusive range."""
    if pages is None or pages == "":
        return None
    if isinstance(pages, int):
        first = last = pages
    else:
        numbers = [int(n) for n in re.findall(r"\d+", str(pages))]
        if not numbers:
            raise EditorError(f"Couldn't read the pages {pages!r}. Use a page like 5 or a range like 3-7.")
        first, last = numbers[0], numbers[-1]
    if first > last:
        first, last = last, first
    return max(1, first), max(1, last)


def find_chapter(project: Dict[str, Any], chapter: Union[str, int, None]) -> Optional[Dict[str, Any]]:
    """Find a section by id, exact title, number (1-based) or title fragment."""
    if chapter is None or chapter == "":
        return None
    sections = project.get("sections", [])
    text = str(chapter).strip()
    for section in sections:
        if section["id"] == text:
            return section
    lowered = text.lower()
    for section in sections:
        if (section.get("title") or "").strip().lower() == lowered:
            return section
    if text.isdigit() and 1 <= int(text) <= len(sections):
        return sections[int(text) - 1]
    matches = [s for s in sections if lowered in (s.get("title") or "").lower()]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(repr(s.get("title") or s["id"]) for s in sections[:30])
    raise EditorError(f"No single {project.get('section_label', 'chapter')[:-1]} matches {text!r}. Choose one of: {names}")


def _scope(
    project: Dict[str, Any], pages: Union[str, int, None], chapter: Union[str, int, None]
) -> Tuple[Optional[Tuple[int, int]], Optional[Dict[str, Any]]]:
    page_range = parse_pages(pages)
    if page_range and page_range[0] > int(project.get("page_count") or 1):
        raise EditorError(f"The document has {project.get('page_count')} pages.")
    return page_range, find_chapter(project, chapter)


def _paragraphs_in_scope(project, page_range, section):
    for current in project.get("sections", []):
        if section is not None and current["id"] != section["id"]:
            continue
        for paragraph in current["paragraphs"]:
            if page_range and not (page_range[0] <= paragraph["page"] <= page_range[1]):
                continue
            yield current, paragraph


def _scope_body(page_range, section) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if page_range:
        body["pages"] = list(page_range)
    if section is not None:
        body["section_ids"] = [section["id"]]
    return body


def _scope_query(page_range, section) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if page_range:
        query["pages"] = f"{page_range[0]}-{page_range[1]}"
    if section is not None:
        query["sections"] = section["id"]
    return query


def _status_words(status: str) -> str:
    return {
        "ready": "recorded",
        "stale": "changed since recorded",
        "missing": "not recorded yet",
    }.get(status, status)


def export_folder() -> Path:
    configured = os.environ.get(EXPORT_DIR_ENV)
    if configured:
        return Path(configured).expanduser()
    documents = Path.home() / "Documents"
    base = documents if documents.is_dir() else Path.home()
    return base / "Author's Assistant"


# ---------------------------------------------------------------------------
# Tools (plain functions, so they can be tested without an MCP client)
# ---------------------------------------------------------------------------


class AgentTools:
    def __init__(self, client: Optional[EditorClient] = None) -> None:
        self.client = client or EditorClient()

    def list_documents(self) -> Dict[str, Any]:
        projects = self.client.request("GET", "/projects").get("projects", [])
        documents = [
            {
                "document_id": p["id"],
                "title": p["title"],
                "pages": p.get("pages", 1),
                p.get("section_label", "chapters"): p.get("sections", 0),
                "paragraphs": p.get("paragraphs", 0),
                "recorded": p.get("audio", {}).get("ready", 0),
                "changed_since_recorded": p.get("audio", {}).get("stale", 0),
                "not_recorded": p.get("audio", {}).get("missing", 0),
                "source_file": p.get("source_filename", ""),
            }
            for p in projects
        ]
        return {"documents": documents}

    def read_document(
        self,
        document_id: str,
        pages: Union[str, int, None] = None,
        chapter: Union[str, int, None] = None,
    ) -> Dict[str, Any]:
        project = self.client.project(document_id)
        page_range, section = _scope(project, pages, chapter)
        paragraphs: List[Dict[str, Any]] = []
        used = 0
        truncated_at_page = None
        for current, paragraph in _paragraphs_in_scope(project, page_range, section):
            entry: Dict[str, Any] = {
                "paragraph_id": paragraph["id"],
                "page": paragraph["page"],
                project.get("section_label", "chapters")[:-1]: current.get("title") or "",
                "text": paragraph["text"],
                "audio": _status_words(paragraph["status"]),
            }
            recorded = paragraph.get("recorded_text")
            if recorded is not None and recorded != paragraph["text"]:
                entry["recorded_text"] = recorded
            size = len(paragraph["text"]) + len(recorded or "")
            if paragraphs and used + size > MAX_READ_CHARS:
                truncated_at_page = paragraph["page"]
                break
            used += size
            paragraphs.append(entry)
        result: Dict[str, Any] = {
            "document_id": project["id"],
            "title": project["title"],
            "page_count": project.get("page_count", 1),
            "pages_are": "from the file" if project.get("page_source") == "source" else "estimated at about 300 words each",
            project.get("section_label", "chapters"): [
                {"title": s.get("title") or "", "id": s["id"], "first_page": s["paragraphs"][0]["page"] if s["paragraphs"] else None}
                for s in project.get("sections", [])
            ],
            "paragraphs": paragraphs,
        }
        if truncated_at_page is not None:
            result["note"] = (
                f"Stopped at page {truncated_at_page} to keep this reply short. "
                f"Call read_document again with pages=\"{truncated_at_page}-{truncated_at_page + 9}\" to continue."
            )
        elif not paragraphs:
            result["note"] = "No paragraphs in that range."
        return result

    def edit_paragraph(
        self,
        document_id: str,
        paragraph_id: str,
        new_text: str,
        expected_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"text": new_text}
        if expected_text is not None:
            body["expected_text"] = expected_text
        result = self.client.request(
            "PUT",
            f"/projects/{_clean_id(document_id)}/paragraphs/{_clean_id(paragraph_id)}",
            body,
        )
        changes = result.get("changes", {})
        return {
            "saved": True,
            "changed_paragraphs": changes.get("changed", []),
            "new_paragraphs": changes.get("added", []),
            "removed_paragraphs": changes.get("removed", []),
            "next_step": "Call record_changes when you're done editing to update the audio.",
        }

    def replace_text(
        self,
        document_id: str,
        find: str,
        replace: str,
        pages: Union[str, int, None] = None,
        chapter: Union[str, int, None] = None,
        match_case: bool = True,
        whole_words: bool = False,
    ) -> Dict[str, Any]:
        if not find:
            raise EditorError("Say what text to find.")
        project = self.client.project(document_id)
        page_range, section = _scope(project, pages, chapter)
        pattern = re.escape(find)
        if whole_words:
            pattern = rf"(?<!\w){pattern}(?!\w)"
        regex = re.compile(pattern, 0 if match_case else re.IGNORECASE)
        changed: List[str] = []
        skipped: List[str] = []
        occurrences = 0
        for _section, paragraph in list(_paragraphs_in_scope(project, page_range, section)):
            text = paragraph["text"]
            new_text, count = regex.subn(lambda _m: replace, text)
            if not count:
                continue
            try:
                self.client.request(
                    "PUT",
                    f"/projects/{project['id']}/paragraphs/{paragraph['id']}",
                    {"text": new_text, "expected_text": text},
                )
            except EditorError:
                skipped.append(paragraph["id"])
                continue
            occurrences += count
            changed.append(paragraph["id"])
        result: Dict[str, Any] = {
            "replacements": occurrences,
            "changed_paragraphs": changed,
        }
        if skipped:
            result["skipped_paragraphs"] = skipped
            result["note"] = "Some paragraphs changed while this ran and were left alone. Read them again and retry."
        if changed:
            result["next_step"] = "Call record_changes when you're done editing to update the audio."
        return result

    def record_changes(
        self,
        document_id: str,
        pages: Union[str, int, None] = None,
        chapter: Union[str, int, None] = None,
        rerecord_all: bool = False,
    ) -> Dict[str, Any]:
        project = self.client.project(document_id)
        page_range, section = _scope(project, pages, chapter)
        body = _scope_body(page_range, section)
        body["only_needed"] = not rerecord_all
        job = self.client.request("POST", f"/projects/{project['id']}/generate", body)
        if not job.get("total"):
            return {"job_id": job.get("id"), "status": "done", "message": "Everything in that range is already recorded and up to date."}
        return {
            "job_id": job["id"],
            "status": job["status"],
            "paragraphs_to_record": job["total"],
            "next_step": "Call recording_status with this job_id to follow progress.",
        }

    def recording_status(self, document_id: str, job_id: Optional[str] = None) -> Dict[str, Any]:
        document_id = _clean_id(document_id)
        if job_id:
            job = self.client.request("GET", f"/projects/{document_id}/jobs/{_clean_id(job_id)}")
        else:
            jobs = self.client.request("GET", f"/projects/{document_id}/jobs").get("jobs", [])
            if not jobs:
                return {"status": "idle", "message": "Nothing has been recorded in this session yet."}
            job = sorted(jobs, key=lambda j: j.get("created_at", 0))[-1]
        result = {
            "job_id": job["id"],
            "status": job["status"],
            "recorded": job.get("done", 0),
            "total": job.get("total", 0),
        }
        if job.get("error"):
            result["error"] = job["error"]
        return result

    def export(
        self,
        document_id: str,
        format: str,
        pages: Union[str, int, None] = None,
        chapter: Union[str, int, None] = None,
        folder: Optional[str] = None,
    ) -> Dict[str, Any]:
        fmt = (format or "").lower().lstrip(".")
        if fmt not in AUDIO_FORMATS + DOCUMENT_FORMATS:
            raise EditorError(f"Choose one of: {', '.join(AUDIO_FORMATS + DOCUMENT_FORMATS)}.")
        project = self.client.project(document_id)
        page_range, section = _scope(project, pages, chapter)
        kind = "audio" if fmt in AUDIO_FORMATS else "document"
        query = _scope_query(page_range, section)
        query["format"] = fmt
        data, headers = self.client.request("GET", f"/projects/{project['id']}/export/{kind}", query=query, raw=True)
        name = _filename_from_headers(headers) or f"{project['title'] or 'document'}.{fmt}"
        target_dir = Path(folder).expanduser() if folder else export_folder()
        target_dir.mkdir(parents=True, exist_ok=True)
        target = _unique_path(target_dir / _safe_filename(name))
        target.write_bytes(data)
        return {"saved_to": str(target), "bytes": len(data)}


def _filename_from_headers(headers: Dict[str, str]) -> Optional[str]:
    disposition = next((v for k, v in headers.items() if k.lower() == "content-disposition"), "")
    match = re.search(r"filename\*=UTF-8''([^;]+)", disposition)
    if match:
        return urllib.parse.unquote(match.group(1))
    match = re.search(r'filename="?([^";]+)"?', disposition)
    return match.group(1) if match else None


def _safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "export"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 1000):
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
    return path


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------


def create_server(client: Optional[EditorClient] = None):
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    tools = AgentTools(client)
    server = MCPServer(
        "authors-assistant",
        title="Author's Assistant",
        instructions=INSTRUCTIONS,
    )

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except EditorError as exc:
            raise ToolError(str(exc)) from None

    @server.tool()
    def list_documents() -> Dict[str, Any]:
        """List the documents open in Author's Assistant, with page counts and
        how much of each is recorded."""
        return call(tools.list_documents)

    @server.tool()
    def read_document(
        document_id: str,
        pages: Optional[str] = None,
        chapter: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read a document's paragraphs with their ids and page numbers.

        pages: a page ("5") or range ("3-7"). chapter: a chapter's title,
        number or id. Leave both empty to read from the start. Paragraphs
        whose audio was made from older text include recorded_text."""
        return call(tools.read_document, document_id, pages, chapter)

    @server.tool()
    def edit_paragraph(
        document_id: str,
        paragraph_id: str,
        new_text: str,
        expected_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Replace one paragraph's text. A blank line in new_text splits it
        into several paragraphs; an empty new_text deletes the paragraph.
        Pass expected_text (the text you read) to refuse the edit if the
        author changed the paragraph since."""
        return call(tools.edit_paragraph, document_id, paragraph_id, new_text, expected_text)

    @server.tool()
    def replace_text(
        document_id: str,
        find: str,
        replace: str,
        pages: Optional[str] = None,
        chapter: Optional[str] = None,
        match_case: bool = True,
        whole_words: bool = False,
    ) -> Dict[str, Any]:
        """Replace every occurrence of some text, in the whole document or
        in some pages or one chapter. Good for renaming a character or
        fixing a repeated typo."""
        return call(tools.replace_text, document_id, find, replace, pages, chapter, match_case, whole_words)

    @server.tool()
    def record_changes(
        document_id: str,
        pages: Optional[str] = None,
        chapter: Optional[str] = None,
        rerecord_all: bool = False,
    ) -> Dict[str, Any]:
        """Record audio for paragraphs that are new or changed (all of them
        with rerecord_all), in the whole document, some pages or one chapter.
        Runs in the background; check it with recording_status."""
        return call(tools.record_changes, document_id, pages, chapter, rerecord_all)

    @server.tool()
    def recording_status(document_id: str, job_id: Optional[str] = None) -> Dict[str, Any]:
        """Show progress of a recording started with record_changes (or the
        latest one for the document)."""
        return call(tools.recording_status, document_id, job_id)

    @server.tool()
    def export(
        document_id: str,
        format: str,
        pages: Optional[str] = None,
        chapter: Optional[str] = None,
        folder: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Save the document as audio (mp3, m4b with chapter marks, wav,
        flac, opus) or text (docx, md, txt). Saves to the author's
        Documents/Author's Assistant folder unless folder is given."""
        return call(tools.export, document_id, format, pages, chapter, folder)

    return server


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="authors-assistant-mcp",
        description="Let AI agents work on your Author's Assistant documents (MCP over stdio).",
    )
    parser.add_argument(
        "--url",
        default=None,
        help=f"Where Author's Assistant is running (default {DEFAULT_URL}, or ${URL_ENV}).",
    )
    args = parser.parse_args(argv)
    create_server(EditorClient(args.url)).run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
