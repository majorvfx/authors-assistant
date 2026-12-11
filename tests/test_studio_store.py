import numpy as np
import pytest

from abogen.studio import StudioStore, VoiceSettings
from abogen.studio.alignment import align_tokens, proportional_timings
from abogen.studio.models import STATUS_MISSING, STATUS_READY, STATUS_STALE
from abogen.studio.store import read_wav


@pytest.fixture
def store(tmp_path):
    return StudioStore(tmp_path / "studio")


def _project(store):
    return store.create_project(
        "My Book",
        [
            ("Chapter One", "First paragraph.\n\nSecond paragraph.\n\nThird paragraph."),
            ("Chapter Two", "Another chapter."),
        ],
        source_filename="book.docx",
    )


def _tone(seconds, rate=24000):
    return np.zeros(int(seconds * rate), dtype=np.float32), rate


def test_create_save_and_reload(store):
    project = _project(store)

    loaded = store.load(project.id)

    assert loaded.title == "My Book"
    assert [s.title for s in loaded.sections] == ["Chapter One", "Chapter Two"]
    assert [p.text for p in loaded.sections[0].paragraphs] == [
        "First paragraph.",
        "Second paragraph.",
        "Third paragraph.",
    ]
    assert store.list_projects()[0]["paragraphs"] == 4


def test_editing_one_paragraph_keeps_other_audio(store):
    project = _project(store)
    section = project.sections[0]
    first, second, third = section.paragraphs
    for paragraph in (first, second, third):
        samples, rate = _tone(1.0)
        store.set_paragraph_audio(project, paragraph.id, samples, rate, [], exact=False)

    changes = store.update_section_text(
        project,
        section.id,
        "First paragraph.\n\nSecond paragraph, edited.\n\nThird paragraph.",
    )

    assert changes == {"changed": [second.id], "added": [], "removed": []}
    statuses = [p.status(project.voice) for p in section.paragraphs]
    assert statuses == [STATUS_READY, STATUS_STALE, STATUS_READY]
    assert [p.id for p in section.paragraphs] == [first.id, second.id, third.id]


def test_inserting_and_deleting_paragraphs(store):
    project = _project(store)
    section = project.sections[0]
    first, second, third = section.paragraphs
    samples, rate = _tone(0.5)
    store.set_paragraph_audio(project, second.id, samples, rate, [], exact=False)
    audio_file = store.audio_path(project, second)
    assert audio_file.exists()

    changes = store.update_section_text(
        project, section.id, "First paragraph.\n\nA brand new one.\n\nThird paragraph."
    )
    # A 1:1 replacement keeps the id and marks it stale.
    assert changes["changed"] == [second.id]

    changes = store.update_section_text(
        project, section.id, "First paragraph.\n\nThird paragraph.\n\nNew ending."
    )
    assert changes["removed"] == [second.id]
    assert len(changes["added"]) == 1
    assert not audio_file.exists()
    assert [p.id for p in section.paragraphs][:2] == [first.id, third.id]


def test_changing_voice_marks_audio_stale(store):
    project = _project(store)
    paragraph = project.sections[1].paragraphs[0]
    samples, rate = _tone(0.5)
    store.set_paragraph_audio(project, paragraph.id, samples, rate, [], exact=False)
    assert paragraph.status(project.voice) == STATUS_READY

    store.set_voice(project, VoiceSettings(voice="am_michael"))

    assert paragraph.status(project.voice) == STATUS_STALE
    assert project.sections[0].paragraphs[0].status(project.voice) == STATUS_MISSING


def test_timeline_offsets_words_by_paragraph(store):
    project = _project(store)
    section = project.sections[0]
    first, second, _third = section.paragraphs
    samples, rate = _tone(2.0)
    words = proportional_timings(first.text, 2.0)
    store.set_paragraph_audio(project, first.id, samples, rate, words, exact=False)
    samples, rate = _tone(1.0)
    words = proportional_timings(second.text, 1.0)
    store.set_paragraph_audio(project, second.id, samples, rate, words, exact=False)

    timeline = store.timeline(project, [section.id], gap=0.5)

    entries = timeline["paragraphs"]
    assert entries[0]["start"] == 0.0 and entries[0]["end"] == 2.0
    assert entries[1]["start"] == 2.5 and entries[1]["end"] == 3.5
    assert entries[2]["start"] is None and entries[2]["status"] == STATUS_MISSING
    assert entries[1]["words"][0]["start"] == pytest.approx(2.5)
    assert timeline["duration"] == pytest.approx(3.5)


def test_wav_round_trip(store, tmp_path):
    project = _project(store)
    paragraph = project.sections[1].paragraphs[0]
    samples = np.sin(np.linspace(0, 100, 24000)).astype(np.float32) * 0.5
    store.set_paragraph_audio(project, paragraph.id, samples, 24000, [], exact=False)

    data, rate = read_wav(store.audio_path(project, paragraph))

    assert rate == 24000
    assert len(data) == 24000
    assert np.max(np.abs(data - samples)) < 1e-3
    assert paragraph.duration == pytest.approx(1.0)


def test_invalid_ids_are_rejected(store):
    with pytest.raises(KeyError):
        store.load("../etc")


def test_align_tokens_maps_words_to_characters():
    text = "“Hello,” she said. It’s fine."
    tokens = [
        ("“", None, None),
        ("Hello", 0.1, 0.4),
        (",", 0.4, 0.45),
        ("”", None, None),
        ("she", 0.5, 0.7),
        ("said", 0.7, 0.9),
        (".", 0.9, 0.95),
        ("It's", 1.0, 1.2),
        ("fine", 1.2, 1.5),
        ("unmatched-token", None, None),
    ]

    words = align_tokens(text, tokens)

    spans = [text[w.char_start : w.char_end] for w in words if w.char_start >= 0]
    assert spans == ["Hello", "she", "said", "It’s", "fine"]
    assert words[-1].char_start == -1
    assert words[-1].start == pytest.approx(1.5)


def test_proportional_timings_cover_duration():
    words = proportional_timings("one two three", 3.0)

    assert [w.text for w in words] == ["one", "two", "three"]
    assert words[0].start == 0.0
    assert words[-1].end == pytest.approx(3.0)
    assert words[2].char_start == 8
