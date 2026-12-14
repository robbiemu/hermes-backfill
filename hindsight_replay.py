"""Opt-in, single-item synchronous Hindsight replay.

The ceiling is an operator-supplied character limit on MemoryItem.content.
Never enqueue these parts through sync_turn. That path can resend the session
prefix on switch and retry ambiguous synchronous writes during shutdown.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from . import engine
from .engine import BackfillError

KEY = engine.HINDSIGHT_PENDING


def _encode(messages):
    return json.dumps(messages, ensure_ascii=False)


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def split(messages, ceiling):
    """Keep the turn whole when possible. Only split content, never the serialized JSON."""
    if not messages or type(ceiling) is not int or ceiling < 1:
        raise BackfillError("Provide a positive --hindsight-chunk-chars limit.")
    for msg in messages:
        text = msg["content"]
        if not isinstance(text, str) or not text:
            raise BackfillError("Expected nonempty Hindsight text messages.")
        if ("⟦hs-att:" in text or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) == 127
                                      or 0xD800 <= ord(c) <= 0xDFFF for c in text)):
            raise BackfillError("Chunked Hindsight import requires plain text without attachment markers or unsafe characters.")
    if len(_encode(messages)) <= ceiling:
        yield messages
        return
    for msg in messages:
        text = msg["content"]
        room = ceiling - len(_encode([{**msg, "content": ""}]))
        start = 0
        while start < len(text):
            lo, hi = start, min(len(text), start + room)
            # Quotes, backslashes and newlines expand in the inner JSON array.
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len(_encode([{**msg, "content": text[start:mid]}])) <= ceiling:
                    lo = mid
                else:
                    hi = mid - 1
            if lo == start:
                raise BackfillError("--hindsight-chunk-chars is too small for a message and its timestamp.")
            if lo < len(text):
                for separator in ("\n\n", "\n", ". ", " "):
                    cut = text.rfind(separator, start + (lo - start) // 2, lo)
                    if cut >= start:
                        lo = cut + len(separator)
                        break
            yield [{**msg, "content": text[start:lo]}]
            start = lo


def _when(turn, role, fallback):
    # pair_turns takes the last nonempty answer following the latest user.
    for msg in reversed(turn.messages):
        if msg.get("role") == role and engine._text(msg.get("content")):
            value = msg.get("timestamp")
            if isinstance(value, (int, float)):
                fallback = value
            break
    try:
        return datetime.fromtimestamp(fallback, timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError, TypeError) as exc:
        raise BackfillError("Invalid Hindsight source timestamp.") from exc


def _validate(provider):
    if (getattr(provider, "_mode", None) not in ("local_external", "cloud")
            or getattr(provider, "_retain_async", None) is not False
            or getattr(provider, "_auto_retain", None) is not True
            or getattr(provider, "_bank_source", None) != "bank_id"
            or not getattr(provider, "_bank_id", None)
            or getattr(provider, "_write_bank_ids", None) != [provider._bank_id]
            or not all(callable(getattr(provider, name, None)) for name in (
                "_build_turn_messages", "_build_metadata", "_build_retain_kwargs", "_retain_batch"))):
        raise BackfillError("Chunked replay requires a compatible Hindsight provider, one fixed external bank, "
                            "auto_retain enabled and retain_async false.")


def preview_provider():
    """Read the installed provider's settings without initializing a manager, SDK client or daemon."""
    try:
        from plugins.memory import import_provider_module
        mod = import_provider_module("hindsight")
        cfg = mod._load_config()
        provider = mod.HindsightMemoryProvider()
        provider._mode = cfg.get("mode", "cloud")
        provider._apply_connection_settings(cfg)
        provider._apply_retain_settings(cfg)
        _validate(provider)
        return provider
    except (AttributeError, ImportError, TypeError) as exc:
        raise BackfillError("Installed Hindsight provider lacks the chunked import interface.") from exc


@dataclass(frozen=True)
class Part:
    turn: int
    content: str
    messages: int
    timestamp: str


def _parts(provider, session, ceiling):
    # Preserve MemoryManager.sync_all's transcript-aware sanitization *before*
    # splitting. A secret may span parts or be identified only in a tool result.
    try:
        from agent.memory_manager import MemoryManager, _redact_for_provider
        strip = MemoryManager._strip_skill_scaffolding
    except (AttributeError, ImportError) as exc:
        raise BackfillError("Chunked replay requires Hermes's provider redaction hooks.") from exc

    for index, turn in enumerate(session.turns, 1):
        user = strip(turn.user)
        if not user:
            raise BackfillError("Hermes excluded a user turn. No Hindsight checkpoint was advanced.")
        user, answer, _ = _redact_for_provider(user, turn.assistant, turn.messages)
        messages = provider._build_turn_messages(user, answer)
        if [m.get("role") for m in messages] != ["user", "assistant"]:
            raise BackfillError("Unsupported Hindsight message layout.")
        for message in messages:
            message["timestamp"] = _when(turn, message["role"], session.started_at)
        for group in split(messages, ceiling):
            yield Part(index, _encode(group), len(group), group[0]["timestamp"])


def _manifest(provider, session, ceiling, parts):
    # The changing audit clock is not part of document identity. Freeze the
    # entire plan so a revised partition cannot reuse a different part's ID.
    from hermes_constants import get_hermes_home

    scope = ["backfill-v1", str(get_hermes_home().resolve()), provider._api_url, provider._bank_id,
             provider._retain_source, provider._retain_context, provider._retain_tags,
             provider._observation_scopes, provider._retain_strategy, session.ids,
             session.source, session.parent_session_id, ceiling, [engine.turn_key(t) for t in session.turns]]
    return _digest(_encode([scope, [[p.turn, _digest(p.content)] for p in parts]]))


def describe(record):
    text = f"Hindsight progress: {record['confirmed']}/{record['total']} parts confirmed"
    if record.get("pending"):
        text += (f"\nUnconfirmed document: {record['pending']}\nContent SHA-256: {record['sha256']}"
                 "\nCheck the document in the bank before using 'backfill resolve-hindsight'.")
    return text


def preview(plan, ceiling, record):
    """Return per-session digests and counts. Discard serialized content after each session."""
    if not plan.sessions and not record:
        return []
    provider = preview_provider()
    manifests = []
    requests = 0
    for session in plan.sessions:
        parts = list(_parts(provider, session, ceiling))
        manifests.append(_manifest(provider, session, ceiling, parts))
        requests += len(parts)
    if record:
        if not manifests or manifests[0] != record["plan"]:
            raise BackfillError("Unfinished Hindsight session. Resume with the original selection, bank and chunk limit.")
        requests -= record["confirmed"]
    print(f"Hindsight requests: {requests} remaining, one item at a time, up to {ceiling} characters each")
    if record:
        print(describe(record))
    return manifests


def resolve(state, doc, stored):
    """Manual reconciliation of an ambiguous POST. Never contacts Hindsight."""
    record = state.get(KEY)
    if not record or not doc or record.get("pending") != doc:
        raise BackfillError("Document ID does not match the unresolved Hindsight write.")
    state.set(KEY, {**record, "confirmed": record["confirmed"] + int(stored), "pending": None})
    print("Resolution recorded. No request sent. Resume the same chunked import.")


def _send(provider, session, part, ordinal, total, doc):
    metadata = provider._build_metadata(message_count=part.messages, turn_index=part.turn)
    metadata.update(session_id=session.session_id, platform=session.source, backfill_part=str(ordinal),
                    backfill_parts=str(total), backfill_sha256=_digest(part.content))
    tags = [f"session:{session.session_id}"]
    if session.parent_session_id and session.parent_session_id != session.session_id:
        tags.append(f"parent:{session.parent_session_id}")
    item = provider._build_retain_kwargs(part.content, metadata=metadata, context=provider._retain_context,
                                         tags=tags, occurred_at=part.timestamp)
    if item.get("content") != part.content or item.get("document_id") or item.get("update_mode"):
        raise BackfillError("Unexpected Hindsight item encoding.")
    response = provider._retain_batch(item, bank_id=provider._bank_id, document_id=doc, retain_async=False)
    if not (response.success is True and response.bank_id == provider._bank_id
            and response.items_count == 1 and response.var_async is False
            and not response.operation_id and not response.operation_ids):
        raise BackfillError("Unexpected Hindsight acknowledgement.")


def run(manager, plan, ceiling, manifests, state, mark):
    provider = next((p for p in manager.providers if p.name == "hindsight"), None)
    _validate(provider)
    if (not callable(getattr(manager, "_owner_allows", None))
            or not callable(getattr(manager, "_fork_turn_hooks_suppressed", None))
            or manager._fork_turn_hooks_suppressed() or not manager._owner_allows("sync_turn")):
        raise BackfillError("Hermes did not authorize this profile to sync turns.")
    for n, (session, manifest) in enumerate(zip(plan.sessions, manifests, strict=True), 1):
        parts = list(_parts(provider, session, ceiling))
        if _manifest(provider, session, ceiling, parts) != manifest:
            raise BackfillError("Hindsight destination or content changed after preview.")
        record = state.get(KEY) or {
            "plan": manifest, "ids": session.ids, "keys": [engine.turn_key(turn) for turn in session.turns],
            "confirmed": 0, "total": len(parts), "ceiling": ceiling, "pending": None,
        }
        if (record["plan"] != manifest or record["total"] != len(parts) or record.get("pending")
                or not 0 <= record["confirmed"] <= len(parts)):
            raise BackfillError(describe(record))
        for i in range(record["confirmed"], len(parts)):
            doc = "backfill-" + _digest(f"{manifest}:{i}")
            print(f"[{n}/{len(plan.sessions)}] Hindsight part {i + 1}/{len(parts)}", flush=True)
            # A process death between POST and local acknowledgement must block a blind retry.
            record = {**record, "pending": doc, "sha256": _digest(parts[i].content)}
            state.set(KEY, record)
            try:
                _send(provider, session, parts[i], i + 1, len(parts), doc)
            except Exception as exc:
                # Server errors can contain a copy of the request or credentials.
                raise BackfillError(f"Hindsight write not confirmed ({type(exc).__name__}).\n"
                                    + describe(record)) from None
            record = {**record, "pending": None, "confirmed": i + 1}
            state.set(KEY, record)
        mark(record["ids"], record["keys"])
        state.set(KEY, None)
