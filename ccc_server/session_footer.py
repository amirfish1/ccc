"""Carry a session-state footer across replies that say it did not change.

A turn woken by a notification rarely changes what the owner must do, so the
prompt hook lets the agent answer with ``<session-state>UNCHANGED</session-state>``,
optionally followed by only the fields that did change. Readers call
:func:`carry` to turn that marker back into the full footer; nothing else
needs to know the short form exists. Stdlib only.
"""
import re

_BLOCK_RE = re.compile(r"<session-state>\s*(.*?)\s*</session-state>", re.I | re.S)
_FIELD_RE = re.compile(
    r"^(?:<!--[ \t]*)?(DID|INSIGHT|NEXT_STEP_USER|NEXT_ACTION|COMPLETION)[ \t]*:[ \t]*(.*?)[ \t]*(?:-->)?[ \t]*$",
    re.I | re.M)
_UNCHANGED_RE = re.compile(r"UNCHANGED\b(?!\s*:)", re.I)
_VISIBLE = ("DID", "INSIGHT", "NEXT_STEP_USER")
_MACHINE = ("NEXT_ACTION", "COMPLETION")


def _last_block(text):
    if not text or "<session-state>" not in text:
        return None
    found = None
    for found in _BLOCK_RE.finditer(text):
        pass
    return found


def is_unchanged(text):
    block = _last_block(text)
    return bool(block and _UNCHANGED_RE.match(block.group(1)))


def full_footer(text):
    """The last footer block when it stands on its own, else ''."""
    block = _last_block(text)
    return block.group(0) if block and not _UNCHANGED_RE.match(block.group(1)) else ""


def _fields(block):
    return {m.group(1).upper(): m.group(2) for m in _FIELD_RE.finditer(block)}


def carry(text, previous):
    """Replace an UNCHANGED marker in ``text`` with the ``previous`` footer.

    Fields written after the marker win. Text without a marker, or without a
    known earlier footer, is returned as is.
    """
    if not previous or not is_unchanged(text):
        return text
    block = _last_block(text)
    changed = _fields(block.group(1))
    merged = _fields(previous)
    if "NEXT_STEP_USER" in changed:
        # Old buttons must never answer a new question.
        merged.pop("NEXT_ACTION", None)
    merged.update(changed)
    if not merged:
        return text
    lines = [f"{k}: {merged[k]}" for k in _VISIBLE if k in merged]
    machine = [f"{k}: {merged[k]}" for k in _MACHINE if k in merged]
    if machine:
        lines += ["<!--", *machine, "-->"]
    footer = "<session-state>\n" + "\n".join(lines) + "\n</session-state>"
    return text[:block.start()] + footer + text[block.end():]


def record(meta, text):
    """Store an assistant text in transcript metadata, footer resolved.

    The earlier footer is kept separately only while a later message has
    replaced the text that held it, so finished sessions store it once.
    """
    previous = from_meta(meta)
    text = carry(text, previous)
    meta["last_assistant_text"] = text
    if previous and not full_footer(text):
        meta["carried_footer"] = previous
    else:
        meta.pop("carried_footer", None)


def from_meta(meta):
    """The newest full footer known to transcript metadata, or ''."""
    return full_footer(meta.get("last_assistant_text")) or meta.get("carried_footer") or ""


def resolve(text, session_id):
    """``carry`` for readers that hold only a message and its session id."""
    if not is_unchanged(text):
        return text
    from pathlib import Path
    from ccc_server import core
    try:
        path = core.conversation_transcript_path(session_id)
        if path and Path(path).suffix == ".jsonl":
            return carry(text, from_meta(core._extract_tail_meta(Path(path))))
    except (OSError, ValueError, TypeError):
        pass
    return text
