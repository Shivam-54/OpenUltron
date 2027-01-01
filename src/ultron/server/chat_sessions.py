"""Lightweight atomic per-session chat persistence for Ultron."""

from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ultron.core.paths import get_config_dir

MAX_SESSIONS = 50
MAX_MESSAGES_PER_SESSION = 200
MAX_TEXT_CHARS = 4000
DEFAULT_TITLE = "New chat"

_lock = threading.Lock()


def chats_path() -> Path:
    return get_config_dir() / "ultron_chats.json"


def _new_session(title: str = DEFAULT_TITLE) -> dict[str, Any]:
    now = time.time()
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()[:80] or DEFAULT_TITLE
    return {
        "id": f"chat-{uuid.uuid4().hex[:12]}",
        "title": clean_title,
        "created_at": now,
        "updated_at": now,
        "messages": [],
    }


def _auto_title(text: str, max_len: int = 44) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return DEFAULT_TITLE
    if len(clean) <= max_len:
        return clean
    cut = clean[:max_len]
    space = cut.rfind(" ")
    if space >= 12:
        cut = cut[:space]
    return cut.rstrip(" ,.;:!?-") or clean[:max_len]


def _normalize_message(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    raw_role = str(entry.get("role") or "").strip().lower()
    role = "user" if raw_role == "user" else "ultron"
    text = str(entry.get("text") or entry.get("content") or "")[:MAX_TEXT_CHARS]
    if not text.strip():
        return None
    msg_id = str(entry.get("id") or "").strip() or f"m-{uuid.uuid4().hex[:12]}"
    try:
        ts = float(entry.get("ts") if entry.get("ts") is not None else time.time())
    except (TypeError, ValueError):
        ts = time.time()
    return {"id": msg_id, "role": role, "text": text, "ts": ts}


def _normalize_store(raw: Any) -> tuple[dict[str, Any], bool]:
    changed = False
    sessions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(raw, dict) and isinstance(raw.get("sessions"), list):
        for item in raw["sessions"]:
            if not isinstance(item, dict):
                changed = True
                continue
            sid = str(item.get("id") or "").strip() or f"chat-{uuid.uuid4().hex[:12]}"
            if sid in seen_ids:
                changed = True
                continue
            seen_ids.add(sid)
            now = time.time()
            try:
                created_at = float(item.get("created_at") or now)
            except (TypeError, ValueError):
                created_at = now
            try:
                updated_at = float(item.get("updated_at") or created_at)
            except (TypeError, ValueError):
                updated_at = created_at
            title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:80] or DEFAULT_TITLE
            raw_msgs = item.get("messages") if isinstance(item.get("messages"), list) else []
            msgs: list[dict[str, Any]] = []
            seen_msgs: set[str] = set()
            for entry in raw_msgs:
                norm = _normalize_message(entry)
                if norm is None or norm["id"] in seen_msgs:
                    continue
                seen_msgs.add(norm["id"])
                msgs.append(norm)
            msgs = msgs[-MAX_MESSAGES_PER_SESSION:]
            sessions.append(
                {
                    "id": sid,
                    "title": title,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "messages": msgs,
                }
            )
    else:
        changed = True

    if not sessions:
        sessions = [_new_session()]
        changed = True

    sessions.sort(key=lambda s: (s["updated_at"], s["created_at"]), reverse=True)
    if len(sessions) > MAX_SESSIONS:
        sessions = sessions[:MAX_SESSIONS]
        changed = True

    active_id = str(raw.get("active_id") or "").strip() if isinstance(raw, dict) else ""
    if not any(s["id"] == active_id for s in sessions):
        active_id = sessions[0]["id"]
        changed = True

    return {"active_id": active_id, "sessions": sessions}, changed


def _load_unlocked() -> dict[str, Any]:
    path = chats_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    store, changed = _normalize_store(raw)
    if changed:
        _write_unlocked(store)
    return store


def _write_unlocked(store: dict[str, Any]) -> None:
    store["sessions"].sort(key=lambda s: (s["updated_at"], s["created_at"]), reverse=True)
    if len(store["sessions"]) > MAX_SESSIONS:
        keep = store["sessions"][:MAX_SESSIONS]
        keep_ids = {s["id"] for s in keep}
        store["sessions"] = keep
        if store["active_id"] not in keep_ids:
            store["active_id"] = keep[0]["id"]
    path = chats_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(store, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def _summary(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": session["id"],
        "title": session["title"],
        "created_at": session["created_at"],
        "updated_at": session["updated_at"],
        "message_count": len(session["messages"]),
    }


def list_sessions() -> dict[str, Any]:
    with _lock:
        store = _load_unlocked()
        active = next(
            (s for s in store["sessions"] if s["id"] == store["active_id"]),
            store["sessions"][0],
        )
        return {
            "active_id": active["id"],
            "sessions": [_summary(s) for s in store["sessions"]],
            "active": copy.deepcopy(active),
        }


def create_session(title: str = DEFAULT_TITLE) -> dict[str, Any]:
    with _lock:
        store = _load_unlocked()
        session = _new_session(title)
        store["sessions"].insert(0, session)
        store["active_id"] = session["id"]
        _write_unlocked(store)
        return copy.deepcopy(session)


def get_session(chat_id: str) -> dict[str, Any] | None:
    sid = str(chat_id or "").strip()
    with _lock:
        store = _load_unlocked()
        session = next((s for s in store["sessions"] if s["id"] == sid), None)
        return copy.deepcopy(session) if session is not None else None


def activate_session(chat_id: str) -> dict[str, Any] | None:
    sid = str(chat_id or "").strip()
    with _lock:
        store = _load_unlocked()
        session = next((s for s in store["sessions"] if s["id"] == sid), None)
        if session is None:
            return None
        store["active_id"] = sid
        _write_unlocked(store)
        return copy.deepcopy(session)


def rename_session(chat_id: str, title: str) -> dict[str, Any] | None:
    sid = str(chat_id or "").strip()
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()[:80]
    if not clean_title:
        raise ValueError("Chat title cannot be empty.")
    with _lock:
        store = _load_unlocked()
        session = next((s for s in store["sessions"] if s["id"] == sid), None)
        if session is None:
            return None
        session["title"] = clean_title
        session["updated_at"] = time.time()
        _write_unlocked(store)
        return copy.deepcopy(session)


def append_messages(chat_id: str, entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    sid = str(chat_id or "").strip()
    with _lock:
        store = _load_unlocked()
        session = next((s for s in store["sessions"] if s["id"] == sid), None)
        if session is None:
            return None
        existing_ids = {m["id"] for m in session["messages"]}
        added_any = False
        for entry in entries or []:
            norm = _normalize_message(entry)
            if norm is None or norm["id"] in existing_ids:
                continue
            existing_ids.add(norm["id"])
            session["messages"].append(norm)
            added_any = True
            if session["title"] == DEFAULT_TITLE and norm["role"] == "user":
                session["title"] = _auto_title(norm["text"])
        if added_any:
            session["messages"] = session["messages"][-MAX_MESSAGES_PER_SESSION:]
            session["updated_at"] = time.time()
            _write_unlocked(store)
        return copy.deepcopy(session)


def delete_session(chat_id: str) -> dict[str, Any] | None:
    sid = str(chat_id or "").strip()
    with _lock:
        store = _load_unlocked()
        remaining = [s for s in store["sessions"] if s["id"] != sid]
        if len(remaining) == len(store["sessions"]):
            return None
        if not remaining:
            fresh = _new_session()
            remaining = [fresh]
            store["active_id"] = fresh["id"]
        elif store["active_id"] == sid:
            remaining.sort(key=lambda s: (s["updated_at"], s["created_at"]), reverse=True)
            store["active_id"] = remaining[0]["id"]
        store["sessions"] = remaining
        _write_unlocked(store)
        active = next(
            (s for s in store["sessions"] if s["id"] == store["active_id"]),
            store["sessions"][0],
        )
        return {
            "deleted": True,
            "active_id": active["id"],
            "active": copy.deepcopy(active),
        }
