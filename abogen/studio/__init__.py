"""Studio: edit a document, listen to it with word highlighting, regenerate.

A studio project keeps the document as sections (chapters or pages) made of
paragraphs. Each paragraph owns its own audio clip and word timings, so an
edit only invalidates the paragraphs that changed.
"""

from .models import Paragraph, Section, StudioProject, VoiceSettings, WordTiming
from .store import StudioStore, get_studio_root

__all__ = [
    "Paragraph",
    "Section",
    "StudioProject",
    "StudioStore",
    "VoiceSettings",
    "WordTiming",
    "get_studio_root",
]
