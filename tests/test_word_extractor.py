import shutil
import subprocess
from pathlib import Path

import pytest

docx = pytest.importorskip("docx")
from docx.enum.text import WD_BREAK  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402

from abogen.domain.file_type import chapter_label, infer_file_type  # noqa: E402
from abogen.text_extractor import extract_from_path  # noqa: E402


def _save(document, tmp_path: Path, name: str = "manuscript.docx") -> Path:
    path = tmp_path / name
    document.save(str(path))
    return path


def test_docx_splits_chapters_on_heading_1(tmp_path):
    document = docx.Document()
    document.core_properties.title = "The Long Road"
    document.core_properties.author = "Jane Writer"
    document.add_paragraph("The Long Road", style="Title")
    document.add_heading("Chapter One", level=1)
    document.add_paragraph("It was a quiet morning.")
    document.add_heading("A smaller heading", level=2)
    document.add_paragraph("Still chapter one.")
    document.add_heading("Chapter Two", level=1)
    document.add_paragraph("The road went on.")

    result = extract_from_path(_save(document, tmp_path))

    titles = [chapter.title for chapter in result.chapters]
    assert titles == ["manuscript", "Chapter One", "Chapter Two"]
    assert result.chapters[1].text.startswith("Chapter One")
    assert "Still chapter one." in result.chapters[1].text
    assert result.chapters[2].text.endswith("The road went on.")
    assert result.metadata["title"] == "The Long Road"
    assert result.metadata["artist"] == "Jane Writer"


def test_docx_without_headings_splits_on_page_breaks(tmp_path):
    document = docx.Document()
    document.add_paragraph("Page one text.")
    paragraph = document.add_paragraph("More page one.")
    paragraph.add_run().add_break(WD_BREAK.PAGE)
    document.add_paragraph("Page two text.")
    document.add_page_break()
    document.add_paragraph("Page three text.")

    result = extract_from_path(_save(document, tmp_path))

    assert [chapter.title for chapter in result.chapters] == ["Page 1", "Page 2", "Page 3"]
    assert result.chapters[0].text == "Page one text.\n\nMore page one."
    assert result.chapters[1].text == "Page two text."
    assert result.chapters[2].text == "Page three text."


def test_docx_uses_rendered_page_breaks_when_no_explicit_breaks(tmp_path):
    document = docx.Document()
    document.add_paragraph("First page.")
    paragraph = document.add_paragraph()
    run = paragraph.add_run()
    run._r.append(OxmlElement("w:lastRenderedPageBreak"))
    run_text = OxmlElement("w:t")
    run_text.text = "Second page."
    run._r.append(run_text)

    result = extract_from_path(_save(document, tmp_path))

    assert [chapter.title for chapter in result.chapters] == ["Page 1", "Page 2"]
    assert result.chapters[1].text == "Second page."


def test_docx_plain_document_is_one_section(tmp_path):
    document = docx.Document()
    document.add_paragraph("Just one paragraph.")
    document.add_paragraph("And another.")

    result = extract_from_path(_save(document, tmp_path))

    assert len(result.chapters) == 1
    assert result.chapters[0].text == "Just one paragraph.\n\nAnd another."


def test_docx_reads_tables_and_skips_tracked_deletions(tmp_path):
    document = docx.Document()
    paragraph = document.add_paragraph("Kept text.")
    deleted = OxmlElement("w:del")
    deleted_run = OxmlElement("w:r")
    deleted_text = OxmlElement("w:delText")
    deleted_text.text = " Removed words."
    deleted_run.append(deleted_text)
    deleted.append(deleted_run)
    paragraph._p.append(deleted)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Name"
    table.cell(0, 1).text = "Value"

    result = extract_from_path(_save(document, tmp_path))

    text = result.chapters[0].text
    assert "Kept text." in text
    assert "Removed words" not in text
    assert "Name | Value" in text


def test_word_file_type_helpers():
    assert infer_file_type(Path("book.docx")) == "docx"
    assert infer_file_type(Path("book.DOC")) == "docx"
    assert chapter_label("docx") == "chapters"


@pytest.mark.skipif(
    not (shutil.which("soffice") or shutil.which("libreoffice")),
    reason="LibreOffice is not installed",
)
def test_legacy_doc_is_converted_with_libreoffice(tmp_path):
    document = docx.Document()
    document.add_heading("Opening", level=1)
    document.add_paragraph("Converted from an old Word file.")
    source = _save(document, tmp_path, "legacy.docx")
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    out_dir = tmp_path / "doc"
    out_dir.mkdir()
    subprocess.run(
        [soffice, "--headless", "--convert-to", "doc", "--outdir", str(out_dir), str(source)],
        check=True,
        capture_output=True,
        timeout=180,
    )
    doc_path = out_dir / "legacy.doc"
    assert doc_path.exists()

    result = extract_from_path(doc_path)

    assert result.chapters[0].title == "Opening"
    assert "Converted from an old Word file." in result.chapters[0].text


def test_legacy_doc_without_libreoffice_gives_helpful_error(tmp_path, monkeypatch):
    from abogen import word_extractor

    monkeypatch.setattr(word_extractor, "_find_soffice", lambda: None)
    doc_path = tmp_path / "old.doc"
    doc_path.write_bytes(b"not really a doc")

    with pytest.raises(ValueError, match="LibreOffice"):
        extract_from_path(doc_path)
