"""Extract a transcript payload from a finished AgentSession history."""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def extract_messages(history) -> list[dict]:
    """Normalize the session chat history into role/text/ts dicts.

    Accepts either a livekit-agents ChatHistory-like object (``.items``)
    or an already-serialized dict; unknown item shapes are skipped so an
    SDK change never crashes the delivery path.
    """
    items = []
    if history is None:
        return items
    # Check the dict shape first: on a dict, getattr(..., "items") finds
    # the builtin method, not the "items" key.
    if isinstance(history, dict):
        raw = history.get("items")
    else:
        raw = getattr(history, "items", None)
        if callable(raw):
            try:
                raw = raw()
            except TypeError:
                raw = None
    if raw is not None and not hasattr(raw, "__iter__"):
        logger.warning("Unrecognized history shape: %r", type(history))
        return items
    for item in raw or []:
        role = getattr(item, "role", None)
        content = getattr(item, "content", None)
        if role is None and isinstance(item, dict):
            role = item.get("role")
            content = item.get("content")
        if role not in ("user", "assistant"):
            continue
        text = _content_text(content)
        if text:
            items.append({"role": role, "text": text})
    return items


def _content_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, (list, tuple)):
        parts = [c for c in content if isinstance(c, str)]
        return " ".join(parts).strip()
    return str(content).strip()


def build_payload(room_name, channel_sid, history, duration_secs,
                  summary="") -> dict:
    messages = extract_messages(history)
    if not summary:
        # Keep a short extract of the caller's request and the agent's reply
        # without sending the transcript to another model on shutdown.
        first = next((i for i, msg in enumerate(messages)
                      if msg["role"] == "user"), None)
        if first is not None:
            summary = "Caller: " + messages[first]["text"][:300]
            reply = next((msg["text"] for msg in reversed(messages[first + 1:])
                          if msg["role"] == "assistant"), "")
            if reply:
                summary += " / Agent: " + reply[:300]
    return {
        "room_name": room_name,
        "channel_sid": channel_sid,
        "messages": messages,
        "summary": summary or "",
        "duration_secs": int(duration_secs or 0),
    }
