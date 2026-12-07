"""Tiptap JSON ↔ Markdown through the prototype's server-side schema."""

import json
import subprocess
from copy import deepcopy

from django.core.exceptions import ValidationError

MAX_CONTENT_BYTES = 1_000_000


def normalize_content(*, content=None, markdown=None, plain=False):
    if (content is None) == (markdown is None):
        raise ValidationError("Provide exactly one of content and markdown.")
    payload = {"markdown": markdown} if markdown is not None else {"content": content}
    try:
        encoded = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Content must be JSON.") from exc
    if len(encoded.encode()) > MAX_CONTENT_BYTES:
        raise ValidationError("Text is too large.")
    if plain:
        text = markdown if markdown is not None else content.get("text") if isinstance(content, dict) else None
        if not isinstance(text, str):
            raise ValidationError('Plain content must contain a string: {"text": "..."}.')
        return {"text": text}, text
    try:
        result = subprocess.run(
            ["node", "--max-old-space-size=2048", "/opt/jrc-texts/bridge.mjs"],
            input=encoded,
            text=True,
            capture_output=True,
            timeout=10,
            check=True,
        )
        normalized = json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        raise ValidationError("Content does not match the editor schema.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValidationError("Text conversion took too long.") from exc
    return normalized["content"], normalized["text"]


def markdown_to_content(text):
    return normalize_content(markdown=text)[0]


def content_to_markdown(content):
    return normalize_content(content=content)[1]


# P1-B30: for a rich document ``TextVersion.text`` is Markdown, the exchange format of the API and MCP
# (``<`` is stored as ``&lt;``, ``&`` as ``&amp;``, ``*`` as ``\*``...). It is never shown to people as
# text: a template would escape those entities a second time. Pages read the editor content instead.
_LISTS = ("bulletList", "orderedList", "taskList")


def content_to_plain_text(content):
    """Readable plain text of editor content (Tiptap JSON) for previews; the template escapes it once.

    Blocks are separated by an empty line, list items keep their bullet, number or task box (nested
    items are indented), a hard break is a new line and formatting marks are dropped. Anything that is
    not editor content gives "".
    """
    if not isinstance(content, dict) or content.get("type") != "doc":
        return ""
    return "\n\n".join(_blocks(content.get("content"))).strip("\n")


def _children(node):
    content = node.get("content")
    return [child for child in content if isinstance(child, dict)] if isinstance(content, list) else []


def _inline(node):
    parts = []
    for child in _children(node):
        if child.get("type") == "text" and isinstance(child.get("text"), str):
            parts.append(child["text"])
        elif child.get("type") == "hardBreak":
            parts.append("\n")
    return "".join(parts)


def _headings(content):
    return [node for node in _children(content) if node.get("type") == "heading"]


def output_heading_ids(content):
    return {
        index: output_id
        for index, node in enumerate(_headings(content))
        if (output_id := (node.get("attrs") or {}).get("outputId"))
    }


def assign_output_headings(content, heading_ids, labels, previous=None):
    headings = _headings(content)
    previous_ids = set(output_heading_ids(previous or {}).values())
    custom_titles = {
        (attrs["outputId"], _inline(heading))
        for heading in _headings(previous or {})
        if (attrs := heading.get("attrs", {})).get("outputId") and attrs.get("outputLabel") == ""
    }
    for index, output_id in heading_ids.items():
        output_id = str(output_id)
        if not 0 <= index < len(headings) or (output_id not in labels and output_id not in previous_ids):
            raise ValidationError("Choose outputs of this script and valid top-level heading indices.")
        heading = headings[index]
        heading["attrs"]["outputId"] = output_id
        label = labels.get(output_id)
        title = _inline(heading)
        heading["attrs"]["outputLabel"] = label if title == label and (output_id, title) not in custom_titles else ""


def project_output_headings(content, labels, *, legacy_generated=False):
    """Read existing headings in place. Older browser saves used generated headings."""
    projected = deepcopy(content)
    for heading in _headings(projected):
        attrs = heading.get("attrs", {})
        output_id = attrs.get("outputId")
        if not output_id:
            continue
        label = labels.get(output_id)
        baseline = attrs.get("outputLabel")
        # A single run can be replaced without losing formatting. Preserve custom
        # legacy headings sent by Markdown clients, including headings with mixed marks.
        runs = _children(heading)
        if len(runs) != 1 or runs[0].get("type") != "text":
            continue
        run = runs[0]
        automatic = (
            run["text"] == baseline
            if baseline is not None
            else (run["text"] == label or legacy_generated and attrs.get("level") == 2 and not run.get("marks"))
        )
        if automatic:
            title = label or run["text"]
            attrs["outputLabel"] = title
            run["text"] = title
    return projected


def _blocks(nodes):
    blocks = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        kind = node.get("type")
        if kind in ("paragraph", "heading", "codeBlock"):
            blocks.append(_inline(node))
        elif kind == "blockquote":
            inner = "\n\n".join(_blocks(_children(node)))
            blocks.append("\n".join(f"> {line}" if line else ">" for line in inner.split("\n")))
        elif kind == "horizontalRule":
            blocks.append("———")
        elif kind in _LISTS:
            blocks.append("\n".join(_list_lines(node, indent="")))
    return blocks


def _list_lines(node, indent):
    attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
    number = attrs.get("start") if isinstance(attrs.get("start"), int) else 1
    lines = []
    for item in _children(node):
        item_attrs = item.get("attrs") if isinstance(item.get("attrs"), dict) else {}
        if node.get("type") == "orderedList":
            marker = f"{number}. "
            number += 1
        elif node.get("type") == "taskList":
            marker = "☑ " if item_attrs.get("checked") else "☐ "
        else:
            marker = "• "
        inner = indent + " " * len(marker)
        own = [child for child in _children(item) if child.get("type") not in _LISTS]
        text = "\n".join(_blocks(own)).replace("\n", "\n" + inner)
        lines.append(indent + marker + text)
        for child in _children(item):
            if child.get("type") in _LISTS:
                lines.extend(_list_lines(child, inner))
    return lines
