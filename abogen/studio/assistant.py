"""AI editing assistant for the Editor.

The author gives an instruction ("tighten this", "fix the dialogue
punctuation", "make the narrator sound older") and the model proposes
paragraph-level edits. Nothing changes until the author accepts an edit.

Works with any OpenAI-compatible chat completions API: OpenAI, Anthropic's
OpenAI-compatible endpoint, OpenRouter, or local servers such as Ollama and
LM Studio. The connection (address, API key, model) comes from Abogen's
Settings > LLM page.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

MAX_INPUT_CHARS = 24000
MAX_INSTRUCTION_CHARS = 2000

SYSTEM_PROMPT = """You are an editing assistant inside an audiobook editor used by authors.
The author gives an instruction and a list of paragraphs, each with an id.
Edit only what the instruction asks for. Keep the author's voice, meaning and
formatting. Do not add commentary inside the text.

Reply with one JSON object and nothing else, in this shape:
{"summary": "<one or two sentences on what you changed>",
 "edits": [{"paragraph_id": "<id>", "new_text": "<full new paragraph text>"}]}

Rules:
- Include only paragraphs you changed. Leave "edits" empty if nothing needs changing.
- "new_text" is the complete replacement for that paragraph.
- To delete a paragraph, use an empty "new_text".
- To split a paragraph, put a blank line inside "new_text".
- Use only the paragraph ids you were given."""


class AssistantError(RuntimeError):
    pass


@dataclass
class ProposedEdit:
    paragraph_id: str
    old_text: str
    new_text: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "paragraph_id": self.paragraph_id,
            "old_text": self.old_text,
            "new_text": self.new_text,
        }


def build_user_message(
    instruction: str,
    paragraphs: Sequence[Mapping[str, str]],
    *,
    title: str = "",
) -> str:
    payload = {
        "document_title": title,
        "instruction": instruction,
        "paragraphs": [{"id": p["id"], "text": p["text"]} for p in paragraphs],
    }
    return json.dumps(payload, ensure_ascii=False, indent=1)


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


def _extract_json(content: str) -> Any:
    text = (content or "").strip()
    if not text:
        raise AssistantError("The model returned an empty reply.")
    text = _FENCE_RE.sub("", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise AssistantError("The model's reply wasn't in the expected format. Try again or use a stronger model.")


def parse_reply(content: str, paragraphs: Sequence[Mapping[str, str]]) -> Dict[str, Any]:
    data = _extract_json(content)
    if not isinstance(data, Mapping):
        raise AssistantError("The model's reply wasn't in the expected format.")
    originals = {p["id"]: p["text"] for p in paragraphs}
    edits: List[ProposedEdit] = []
    seen = set()
    for entry in data.get("edits") or []:
        if not isinstance(entry, Mapping):
            continue
        pid = str(entry.get("paragraph_id") or entry.get("id") or "").strip()
        if pid not in originals or pid in seen:
            continue
        new_text = entry.get("new_text")
        if new_text is None:
            new_text = entry.get("text", "")
        new_text = str(new_text).strip()
        if new_text == originals[pid].strip():
            continue
        seen.add(pid)
        edits.append(ProposedEdit(pid, originals[pid], new_text))
    order = {pid: index for index, pid in enumerate(originals)}
    edits.sort(key=lambda e: order[e.paragraph_id])
    summary = str(data.get("summary") or "").strip()
    return {"summary": summary, "edits": [e.to_dict() for e in edits]}


def propose_edits(
    instruction: str,
    paragraphs: Sequence[Mapping[str, str]],
    *,
    title: str = "",
    configuration: Any = None,
    complete: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Ask the model for edits. ``complete`` defaults to the shared LLM client."""
    instruction = (instruction or "").strip()
    if not instruction:
        raise AssistantError("Type an instruction first.")
    if len(instruction) > MAX_INSTRUCTION_CHARS:
        raise AssistantError("That instruction is too long.")
    if not paragraphs:
        raise AssistantError("There is no text to work on. Select some text or a chapter first.")
    total = sum(len(p["text"]) for p in paragraphs)
    if total > MAX_INPUT_CHARS:
        raise AssistantError(
            f"That's about {total:,} characters, more than the assistant handles at once "
            f"({MAX_INPUT_CHARS:,}). Select fewer pages or paragraphs."
        )

    if configuration is None:
        from abogen.normalization_settings import build_llm_configuration, get_runtime_settings

        configuration = build_llm_configuration(get_runtime_settings())
    if not configuration.is_configured():
        raise AssistantError("No AI model is set up. Add one under Settings › LLM.")
    if complete is None:
        from abogen.llm_client import LLMConfiguration, generate_completion

        # Edits take longer than the short normalization calls.
        configuration = LLMConfiguration(
            base_url=configuration.base_url,
            api_key=configuration.api_key,
            model=configuration.model,
            timeout=max(float(configuration.timeout), 180.0),
        )
        complete = generate_completion

    from abogen.llm_client import LLMClientError

    try:
        completion = complete(
            configuration,
            system_message=SYSTEM_PROMPT,
            user_message=build_user_message(instruction, paragraphs, title=title),
            temperature=0.3,
        )
    except LLMClientError as exc:
        raise AssistantError(str(exc)) from exc
    result = parse_reply(getattr(completion, "content", None) or "", paragraphs)
    result["model"] = configuration.model
    return result


def assistant_status() -> Dict[str, Any]:
    from abogen.normalization_settings import build_llm_configuration, get_runtime_settings

    configuration = build_llm_configuration(get_runtime_settings())
    return {
        "configured": configuration.is_configured(),
        "model": configuration.model,
        "base_url": configuration.base_url,
    }
