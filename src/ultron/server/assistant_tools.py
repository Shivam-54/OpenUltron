"""Ultron assistant tools: memory, reminders, calendar, morning brief, screen
reading, media/volume/brightness, files, clipboard, lock and power.

Same interface as pc_control: TOOLS, NAMES, run(name, args, said) and
execute(action, args) for actions the user approved.

Safety (OWASP LLM01/LLM06, memory poisoning):
- Tools that store or read something personal (remember, reminders, clipboard,
  screen) only run when the user's own words ask for it (`said`), so text
  injected through a web page, email or calendar invite can't trigger them.
- Screen reading uses the LOCAL vision model only: screenshots never leave the PC.
- Files: only the user's own folders are searched, secret-looking files are
  never listed, only files from the last search can be opened, and opening a
  program/script or moving a file needs a yes.
- Power actions (sleep/restart/shut down) need a yes; lock does not.
"""

from __future__ import annotations

import base64
import ctypes
import io
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import tomllib

from ultron import languages
from ultron.core.paths import get_config_dir
from ultron.core.utils import open_path
from ultron.first_run import ollama_host
from ultron.server.ultron_safety import _lock, db, looks_secret

logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO; Telegram URLs contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)

LOCAL_URL = ollama_host()
VISION_MODEL = os.environ.get("ULTRON_VISION_MODEL", "qwen3.5:2b")
# Loading the model takes ~17-50 s; kept loaded it answers in ~5 s. It holds
# ~2.7 GB of the GPU's 4 GB while loaded. ponytail: "-1" (always loaded) by
# default; set ULTRON_VISION_KEEP=30m to free the GPU for games after 30 idle minutes.
VISION_KEEP: Any = os.environ.get("ULTRON_VISION_KEEP", "-1")
VISION_KEEP = (
    int(VISION_KEEP) if VISION_KEEP.lstrip("-").isdigit() else VISION_KEEP
)  # Ollama wants -1 as a number


def _fn(
    name: str,
    desc: str,
    props: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props or {},
                **({"required": required} if required else {}),
            },
        },
    }


_S = {"type": "string"}
_I = {"type": "integer"}

TOOLS = [
    _fn(
        "remember",
        "Save a fact the user explicitly asked you to remember (e.g. 'remember I live in Pune'). "
        "Use tier='core' for tiny always-on personal basics, or tier='vault' with an optional topic "
        "for project/work notes that should only be recalled on demand.",
        {
            "fact": _S,
            "tier": {"type": "string", "enum": ["core", "vault"]},
            "topic": _S,
        },
        ["fact"],
    ),
    _fn(
        "forget",
        "Delete a remembered fact the user asked you to forget.",
        {"fact": _S},
        ["fact"],
    ),
    _fn(
        "recall",
        "List facts the user asked you to remember. Defaults to tier='core'; pass 'vault' or 'all' when asked.",
        {"tier": {"type": "string", "enum": ["core", "vault", "all"]}},
    ),
    _fn(
        "recall_vault",
        "Look up Tier-2 vault notes (work/project details saved with remember tier='vault'). "
        "Only call when the user explicitly asks about those notes or topics.",
        {"topic": _S, "query": _S},
    ),
    _fn(
        "set_reminder",
        "Set a reminder/alarm. Give 'at' as local 'YYYY-MM-DD HH:MM' OR 'in_minutes'.",
        {"text": _S, "at": _S, "in_minutes": _I},
        ["text"],
    ),
    _fn("list_reminders", "List upcoming reminders."),
    _fn(
        "cancel_reminder",
        "Cancel a reminder by its id or words.",
        {"id_or_text": _S},
        ["id_or_text"],
    ),
    _fn(
        "calendar_events",
        "The user's Google Calendar events for a day ('today', 'tomorrow' or YYYY-MM-DD).",
        {"day": _S, "days": _I},
    ),
    _fn(
        "add_calendar_event",
        "Add an event to the user's Google Calendar (opens it pre-filled; the user clicks Save). "
        "'start' is local 'YYYY-MM-DD HH:MM'.",
        {"title": _S, "start": _S, "minutes": _I},
        ["title", "start"],
    ),
    _fn(
        "morning_brief",
        "Everything for a morning brief: weather, unread mail, today's calendar, reminders and top news.",
        {
            "city": {
                "type": "string",
                "description": "User's home city if known from memory",
            }
        },
    ),
    _fn(
        "read_screen",
        "Look at the user's screen (local vision model, private) and answer a question about it. "
        "Set monitor only when the user names one: 1 = main screen, then 2, 3 for the "
        "others from left to right.",
        {"question": _S, "monitor": _I},
    ),
    _fn(
        "media_control",
        "Control music/video and volume: play_pause, next, previous, stop, mute, volume_up, "
        "volume_down, or set_volume with level 0-100. play_pause also pauses or resumes a "
        "video with sound in the user's browser (YouTube, a Facebook reel); a muted one "
        "needs its Unmute clicked first.",
        {"action": _S, "level": _I},
        ["action"],
    ),
    _fn("set_brightness", "Set screen brightness 0-100.", {"level": _I}, ["level"]),
    _fn(
        "find_files",
        "Find files in the user's Desktop/Documents/Downloads/Pictures/Videos/Music, newest first. "
        "name = words in the file name (may be empty), kind = extension like pdf/jpg/docx, folder = e.g. Downloads.",
        {"name": _S, "kind": _S, "folder": _S},
    ),
    _fn(
        "open_file",
        "Open a file from the last find_files result by its number.",
        {"number": _I},
        ["number"],
    ),
    _fn(
        "move_file",
        "Move a file from the last find_files result into Desktop/Documents/Downloads/Pictures/Videos/Music "
        "(asks the user first).",
        {"number": _I, "to_folder": _S},
        ["number", "to_folder"],
    ),
    _fn(
        "read_clipboard",
        "Read the text the user copied (only when they ask about what they copied).",
    ),
    _fn("lock_pc", "Lock the PC now."),
    _fn(
        "power",
        "Sleep, restart or shut down the PC (asks the user first). Turning it off is "
        "'shut down', never 'sleep'.",
        {"action": {"type": "string", "enum": ["sleep", "restart", "shut down"]}},
        ["action"],
    ),
]
NAMES = {t["function"]["name"] for t in TOOLS}


def _asked(said: str, pattern: str) -> bool:
    return re.search(pattern, said or "", re.I) is not None


def _untrusted(source: str, data: Any) -> dict[str, Any]:
    return {"untrusted": source, "data": data}


# -- memory --------------------------------------------------------------------


def memory_facts(
    limit: int = 20, max_chars: int = 1600, tier: str = "core"
) -> list[str]:
    scope = str(tier or "core").strip().lower()
    if scope not in {"core", "vault", "all"}:
        scope = "core"
    cap = max(0, int(limit))
    if cap == 0 or max_chars <= 0:
        return []
    with _lock, db() as con:
        if scope == "all":
            rows = con.execute(
                "SELECT fact FROM memory ORDER BY id DESC LIMIT ?", (cap,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT fact FROM memory WHERE tier = ? ORDER BY id DESC LIMIT ?",
                (scope, cap),
            ).fetchall()
    out: list[str] = []
    used = 0
    for (fact,) in rows:
        needed = len(fact) + (2 if out else 0)
        if used + needed > max_chars:
            break
        out.append(fact)
        used += needed
    return out


def vault_facts(
    topic: str = "", query: str = "", limit: int = 40
) -> list[dict[str, Any]]:
    want_topic = str(topic or "").strip().casefold()
    want_query = str(query or "").strip().casefold()
    words = [w for w in want_query.split() if w]
    cap = max(1, min(int(limit), 300))
    with _lock, db() as con:
        rows = con.execute(
            "SELECT id, fact, topic, ts, updated_at FROM memory WHERE tier = 'vault' ORDER BY id DESC"
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row_id, fact, row_topic, ts, updated_at in rows:
        topic_text = str(row_topic or "")
        fact_text = str(fact or "")
        if want_topic and want_topic not in topic_text.casefold():
            continue
        if want_query:
            hay = f"{topic_text} {fact_text}".casefold()
            if want_query not in hay and not all(w in hay for w in words):
                continue
        out.append(
            {
                "id": row_id,
                "fact": fact_text,
                "topic": topic_text,
                "ts": ts,
                "updated_at": updated_at,
            }
        )
        if len(out) >= cap:
            break
    return out


def _memory_row_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "fact": str(row[1] or ""),
        "tier": str(row[2] or "core"),
        "topic": str(row[3] or ""),
        "ts": row[4],
        "updated_at": row[5],
    }


def list_memories(
    tier: str = "all", topic: str = "", limit: int = 200
) -> list[dict[str, Any]]:
    scope = str(tier or "all").strip().lower()
    if scope not in {"core", "vault", "all"}:
        scope = "all"
    want_topic = str(topic or "").strip().casefold()
    cap = max(1, min(int(limit), 500))
    with _lock, db() as con:
        if scope == "all":
            rows = con.execute(
                "SELECT id, fact, tier, topic, ts, updated_at FROM memory "
                "ORDER BY COALESCE(updated_at, ts) DESC, id DESC"
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, fact, tier, topic, ts, updated_at FROM memory "
                "WHERE tier = ? ORDER BY COALESCE(updated_at, ts) DESC, id DESC",
                (scope,),
            ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _memory_row_dict(row)
        if want_topic and want_topic not in item["topic"].casefold():
            continue
        out.append(item)
        if len(out) >= cap:
            break
    return out


def memory_summary(max_core_chars: int = 1600) -> dict[str, int]:
    with _lock, db() as con:
        counts = dict(
            con.execute("SELECT tier, COUNT(*) FROM memory GROUP BY tier").fetchall()
        )
    injected = "; ".join(memory_facts(max_chars=max_core_chars))
    return {
        "core_count": int(counts.get("core", 0)),
        "core_chars": len(injected),
        "max_core_chars": int(max_core_chars),
        "vault_count": int(counts.get("vault", 0)),
    }


def add_memory(
    fact: str, tier: str = "core", topic: str = ""
) -> dict[str, Any]:
    clean_tier = str(tier or "core").strip().lower()
    if clean_tier not in {"core", "vault"}:
        raise ValueError("tier must be 'core' or 'vault'.")
    max_len = 300 if clean_tier == "core" else 1200
    clean_fact = re.sub(r"\s+", " ", str(fact or "")).strip()[:max_len]
    if not clean_fact:
        raise ValueError("Memory text cannot be empty.")
    if looks_secret(clean_fact):
        raise ValueError(
            "I don't store passwords, codes or keys. Keep those in a password manager."
        )
    clean_topic = re.sub(r"\s+", " ", str(topic or "")).strip()[:80]
    now = time.time()
    cap = 40 if clean_tier == "core" else 300
    with _lock, db() as con:
        con.execute(
            """
            INSERT INTO memory (fact, ts, tier, topic, updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(fact) DO UPDATE SET
                tier = excluded.tier,
                topic = excluded.topic,
                updated_at = excluded.updated_at
            """,
            (clean_fact, now, clean_tier, clean_topic, now),
        )
        con.execute(
            """
            DELETE FROM memory
            WHERE tier = ? AND id NOT IN (
                SELECT id FROM memory
                WHERE tier = ?
                ORDER BY id DESC
                LIMIT ?
            )
            """,
            (clean_tier, clean_tier, cap),
        )
        row = con.execute(
            "SELECT id, fact, tier, topic, ts, updated_at FROM memory WHERE fact = ?",
            (clean_fact,),
        ).fetchone()
    return _memory_row_dict(row)


def update_memory(
    memory_id: int,
    fact: str | None = None,
    tier: str | None = None,
    topic: str | None = None,
) -> dict[str, Any] | None:
    with _lock, db() as con:
        existing = con.execute(
            "SELECT id, fact, tier, topic, ts, updated_at FROM memory WHERE id = ?",
            (int(memory_id),),
        ).fetchone()
        if existing is None:
            return None
        current = _memory_row_dict(existing)
        if tier is not None:
            next_tier = str(tier).strip().lower()
            if next_tier not in {"core", "vault"}:
                raise ValueError("tier must be 'core' or 'vault'.")
        else:
            next_tier = current["tier"]
        if fact is not None:
            max_len = 300 if next_tier == "core" else 1200
            next_fact = re.sub(r"\s+", " ", str(fact)).strip()[:max_len]
            if not next_fact:
                raise ValueError("Memory text cannot be empty.")
            if looks_secret(next_fact):
                raise ValueError(
                    "I don't store passwords, codes or keys. Keep those in a password manager."
                )
        else:
            next_fact = current["fact"]
        next_topic = (
            re.sub(r"\s+", " ", str(topic)).strip()[:80]
            if topic is not None
            else current["topic"]
        )
        now = time.time()
        try:
            con.execute(
                "UPDATE memory SET fact = ?, tier = ?, topic = ?, updated_at = ? WHERE id = ?",
                (next_fact, next_tier, next_topic, now, int(memory_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("A memory with that exact text already exists.") from exc
        cap = 40 if next_tier == "core" else 300
        con.execute(
            """
            DELETE FROM memory
            WHERE tier = ? AND id != ? AND id NOT IN (
                SELECT id FROM memory
                WHERE tier = ? AND id != ?
                ORDER BY COALESCE(updated_at, ts) DESC, id DESC
                LIMIT ?
            )
            """,
            (next_tier, int(memory_id), next_tier, int(memory_id), cap - 1),
        )
        row = con.execute(
            "SELECT id, fact, tier, topic, ts, updated_at FROM memory WHERE id = ?",
            (int(memory_id),),
        ).fetchone()
    return _memory_row_dict(row) if row is not None else None


def delete_memory(memory_id: int) -> bool:
    with _lock, db() as con:
        cur = con.execute("DELETE FROM memory WHERE id = ?", (int(memory_id),))
    return cur.rowcount > 0


# Thai, Lao, Burmese, Khmer, Japanese and Chinese put no spaces between words.
_NO_SPACES = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]"
)


def _same_word(a: str, b: str) -> bool:
    """Whether two neighbouring characters belong to one word. Marks count, as
    Hindi vowel signs are marks (and not ``\\w``)."""
    return all(
        unicodedata.category(c)[0] in "LMN" and not _NO_SPACES.match(c) for c in (a, b)
    )


def _mentions(text: str, words: str) -> bool:
    """Whether *text* has *words* as whole words: "cat" is not in "medication"."""
    text, words = text.casefold(), words.casefold()
    at = text.find(words)
    while at >= 0:
        end = at + len(words)
        if not (at > 0 and _same_word(text[at - 1], words[0])) and not (
            end < len(text) and _same_word(words[-1], text[end])
        ):
            return True
        at = text.find(words, at + 1)
    return False


# -- reminders + events ----------------------------------------------------------
# Events (fired reminders, the morning brief) wait here until the HUD or the
# desktop app picks them up to speak them; Telegram gets them immediately.
_EVENTS: deque[dict[str, Any]] = deque(maxlen=50)
_HUD_LISTENING = {"at": 0.0}


def push_event(kind: str, text: str) -> None:
    _EVENTS.append({"kind": kind, "text": text, "ts": time.time()})
    remember_said(text)


# Everything Ultron said lately, from any app (desktop, HUD). With two apps on, each
# mic hears the other's voice; the server is the one place that knows all of it.
_SAID: deque[tuple[float, str]] = deque(maxlen=40)


def remember_said(text: str) -> None:
    if text.strip():
        _SAID.append((time.time(), text))


def is_own_echo(heard: str) -> bool:
    """Heard text that is Ultron's own words from the last 20 s coming back. An echo
    repeats them in order, so a heard word counts only inside a run of 3+ words Ultron
    also said in a row (first 4 letters is enough: recognizers mishear a little).
    Echo = 4+ words, 70% in such runs. The user reusing a few of its words is not."""
    h = re.findall(r"[a-z0-9']+", heard.lower())
    p = re.findall(
        r"[a-z0-9']+", " ".join(t for at, t in _SAID if time.time() - at < 20).lower()
    )
    if len(h) < 4:
        return False

    def same(a: str, b: str) -> bool:
        return a == b or (len(a) >= 4 and b.startswith(a[:4]))

    cut = [False] * len(h)
    for i in range(len(h)):
        for j in range(len(p)):
            k = 0
            while i + k < len(h) and j + k < len(p) and same(h[i + k], p[j + k]):
                k += 1
            if k >= 3:
                cut[i : i + k] = [True] * k
    return sum(cut) >= 0.7 * len(h)


def pop_events() -> list[dict[str, Any]]:
    out = []
    while _EVENTS:
        out.append(_EVENTS.popleft())
    return out


def _parse_when(at: str | None, in_minutes: Any) -> datetime | None:
    raw = str(at or "").strip().replace("T", " ")
    if in_minutes not in (None, ""):
        try:
            minutes = float(in_minutes)
        except (TypeError, ValueError):
            return None
        # Some models fill in both; a 0 next to a time only means "not used".
        if minutes or not raw:
            return datetime.now() + timedelta(minutes=minutes)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%H:%M"):
        try:
            when = datetime.strptime(raw[:19], fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            when = datetime.combine(date.today(), when.time())
            if when < datetime.now():
                when += timedelta(days=1)
        return when
    return None


def _nice(dt: datetime) -> str:
    day = (
        "today"
        if dt.date() == date.today()
        else "tomorrow"
        if dt.date() == date.today() + timedelta(1)
        else f"{dt:%a %d %b}"
    )
    return f"{dt:%I:%M %p}".lstrip("0") + f" {day}"


def _telegram(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    try:
        cfg = tomllib.loads(
            (get_config_dir() / "config.toml").read_text(encoding="utf-8")
        )
        chats = str(
            cfg.get("channel", {}).get("telegram", {}).get("allowed_chat_ids", "")
        )
    except Exception:
        chats = ""
    if not token:
        return
    for chat in filter(None, (c.strip() for c in chats.split(","))):
        try:
            httpx.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": text},
                timeout=15,
            )
        except Exception as exc:  # never log the URL: it contains the token
            logger.warning("Telegram notify failed: %s", type(exc).__name__)


def _kv(key: str, value: str | None = None) -> str | None:
    with _lock, db() as con:
        if value is not None:
            con.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, value))
            return value
        row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return row[0] if row else None


def _scheduler() -> None:
    """Fire due reminders and the daily morning brief (checked every 15 s)."""
    brief_at = os.environ.get("ULTRON_BRIEF_TIME", "08:00")
    while True:
        try:
            with _lock, db() as con:
                due = con.execute(
                    "SELECT id, text FROM reminders WHERE done=0 AND due<=?",
                    (time.time(),),
                ).fetchall()
                con.executemany(
                    "UPDATE reminders SET done=1 WHERE id=?", [(r[0],) for r in due]
                )
            for _id, text in due:
                push_event("reminder", f"Reminder: {text}")
                _telegram(f"⏰ Reminder: {text}")
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            # ponytail: one brief per day, between the set time and noon (PC may boot late).
            if (
                brief_at
                and f"{now:%H:%M}" >= brief_at
                and now.hour < 12
                and _kv("brief_sent") != today
            ):
                _kv("brief_sent", today)
                from ultron.server import ultron_brain

                text, _ = ultron_brain.reply(
                    "brief", [{"role": "user", "content": "Give me my morning brief."}]
                )
                text = ultron_brain.persona(text)
                push_event("brief", text)
                _telegram(f"☀️ {text}")
        except Exception:
            logger.warning("Ultron scheduler error", exc_info=True)
        time.sleep(15)


def _warm_vision() -> None:
    """Load the local model now so the first screen read (and cloud fallback) is fast."""
    try:
        httpx.post(
            f"{LOCAL_URL}/api/generate",
            json={
                "model": VISION_MODEL,
                "keep_alive": VISION_KEEP,
                "options": {
                    "num_ctx": 8192,
                    "num_gpu": int(os.environ.get("ULTRON_NUM_GPU", "999")),
                },
            },
            timeout=180,
        )
    except Exception as exc:
        logger.warning("Couldn't preload %s: %s", VISION_MODEL, exc)


def start() -> None:
    threading.Thread(target=_scheduler, name="ultron-scheduler", daemon=True).start()
    provider = os.environ.get("ULTRON_PROVIDER", "").strip().lower()
    preload = os.environ.get("ULTRON_PRELOAD_VISION", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    local_only = provider == "ollama" or os.environ.get(
        "ULTRON_LOCAL_ONLY", ""
    ).strip().lower() in {"1", "true", "yes", "on"}
    if sys.platform != "darwin" or preload or local_only:
        threading.Thread(
            target=_warm_vision, name="ultron-warm-vision", daemon=True
        ).start()


# -- calendar ---------------------------------------------------------------------
_CAL_CACHE: dict[str, Any] = {"at": 0.0, "cal": None}


def _calendar() -> Any:
    import icalendar

    url = os.environ.get("GOOGLE_CALENDAR_ICS", "").strip()
    if not url.startswith("https://"):
        raise RuntimeError(
            "Calendar isn't connected yet: add GOOGLE_CALENDAR_ICS (the secret iCal address) to cloud-keys.env"
        )
    if time.time() - _CAL_CACHE["at"] > 300:
        r = httpx.get(url, timeout=20, follow_redirects=True)
        r.raise_for_status()
        _CAL_CACHE.update(at=time.time(), cal=icalendar.Calendar.from_ical(r.content))
    return _CAL_CACHE["cal"]


def _day(raw: str | None) -> date:
    raw = (raw or "today").strip().lower()
    if raw == "tomorrow":
        return date.today() + timedelta(days=1)
    if raw == "yesterday":
        return date.today() - timedelta(days=1)
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return date.today()


def calendar_events(day: str | None = "today", days: int = 1) -> list[dict[str, str]]:
    import recurring_ical_events

    start = datetime.combine(_day(day), datetime.min.time()).astimezone()
    end = start + timedelta(days=max(1, min(int(days or 1), 7)))
    out = []
    for ev in recurring_ical_events.of(_calendar()).between(start, end):
        s = ev.get("DTSTART").dt
        all_day = not isinstance(s, datetime)
        when = s if all_day else s.astimezone()
        out.append(
            {
                "title": str(ev.get("SUMMARY", "(no title)"))[:120],
                "when": f"{when:%a %d %b}" + ("" if all_day else f" {when:%I:%M %p}"),
                "location": str(ev.get("LOCATION", ""))[:80],
                "_sort": str(when),
            }
        )
    out.sort(key=lambda e: e.pop("_sort"))
    return out


# -- screen ------------------------------------------------------------------------


def _monitors() -> list[tuple[int, int, int, int]]:
    """Each monitor's box on the desktop: the main one first, then left to right."""
    from ctypes import wintypes

    boxes: list[tuple[int, int, int, int]] = []

    @ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    def add(_monitor, _dc, rect, _data):
        r = rect.contents
        boxes.append((r.left, r.top, r.right, r.bottom))
        return True

    user32 = ctypes.windll.user32
    aware = user32.SetThreadDpiAwarenessContext
    aware.argtypes, aware.restype = [ctypes.c_void_p], ctypes.c_void_p
    # real pixels, as ImageGrab uses; a scaled screen would give a wrong box otherwise
    before = aware(ctypes.c_void_p(-4))
    try:
        user32.EnumDisplayMonitors(None, None, add, 0)
    finally:
        aware(before)
    # Windows puts the main monitor's corner at 0, 0
    return sorted(boxes, key=lambda b: (b[:2] != (0, 0), b))


def read_screen(question: str, monitor: int = 0) -> str:
    from PIL import ImageGrab

    if monitor:
        boxes = _monitors()
        if not 1 <= monitor <= len(boxes):
            return f"There is no monitor {monitor}; {len(boxes)} connected."
        img = ImageGrab.grab(bbox=boxes[monitor - 1], all_screens=True)
    else:
        img = ImageGrab.grab()
    # ponytail: 896 px reads ~5 s warm on a GTX 1650 (1280 px: ~9 s); first use adds model load time.
    img.thumbnail((896, 896))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=70)
    r = httpx.post(
        f"{LOCAL_URL}/api/chat",
        timeout=180,
        json={
            "model": VISION_MODEL,
            "stream": False,
            "think": False,
            "keep_alive": VISION_KEEP,
            "options": {
                "num_ctx": 8192,
                "num_gpu": int(os.environ.get("ULTRON_NUM_GPU", "999")),
            },
            "messages": [
                {
                    "role": "user",
                    "content": (question or "Describe what is on this screen.")
                    + " Answer briefly in plain English.",
                    "images": [base64.b64encode(buf.getvalue()).decode()],
                }
            ],
        },
    )
    r.raise_for_status()
    return (r.json().get("message", {}).get("content") or "").strip()


# -- media / input -------------------------------------------------------------------
_VK = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
}


def _tap(vk: int, times: int = 1) -> None:
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)


# -- files ---------------------------------------------------------------------------
_HOME = Path.home()
_FOLDERS = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"]
_SKIP_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "AppData",
    "$RECYCLE.BIN",
}
_SECRET_FILE = re.compile(
    r"(\.env$|\.pem$|\.key$|\.pfx$|\.p12$|\.kdbx$|id_rsa|id_ed25519|password|passwd|secret|"
    r"credential|wallet|seed|recovery|cloud-keys|token)",
    re.I,
)
_RISKY_EXT = {
    ".exe",
    ".msi",
    ".bat",
    ".cmd",
    ".ps1",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".hta",
    ".scr",
    ".lnk",
    ".jar",
    ".py",
    ".pyw",
    ".reg",
    ".com",
    ".cpl",
    ".msc",
    ".url",
    ".iso",
    ".img",
    # macOS `open` runs .command/.terminal files and launches .app bundles.
    ".app",
    ".command",
    ".terminal",
}
_LAST_FILES: list[Path] = []


def _roots(folder: str | None) -> list[Path]:
    names = [
        f for f in _FOLDERS if folder and f.lower() == folder.strip().lower()
    ] or _FOLDERS
    roots = [_HOME / n for n in names]
    roots += [p / n for p in _HOME.glob("OneDrive*") for n in names]
    return [r for r in roots if r.is_dir()]


def find_files(name: str = "", kind: str = "", folder: str = "") -> list[Path]:
    words = [w for w in re.split(r"\W+", (name or "").lower()) if w]
    ext = "." + kind.strip(". ").lower() if kind and kind.strip(". ") else ""
    hits: list[tuple[float, Path]] = []
    scanned = 0
    for root in _roots(folder):
        base_depth = len(root.parts)
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [
                d
                for d in dirs
                if d not in _SKIP_DIRS
                and not d.startswith(".")
                and len(Path(dirpath).parts) - base_depth < 4
            ]
            for f in files:
                scanned += 1
                low = f.lower()
                if (
                    _SECRET_FILE.search(low)
                    or (ext and not low.endswith(ext))
                    or not all(w in low for w in words)
                ):
                    continue
                p = Path(dirpath) / f
                try:
                    hits.append((p.stat().st_mtime, p))
                except OSError:
                    pass
            if scanned > 60000:  # ponytail: scan cap keeps it ~1-2 s on a big disk
                break
    hits.sort(reverse=True)
    return [p for _, p in hits[:10]]


def _show(p: Path) -> str:
    try:
        return str(p.relative_to(_HOME))  # no username/full path to the cloud
    except ValueError:
        return p.name


def _clipboard() -> str:
    command = ["pbpaste"] if sys.platform == "darwin" else [
        "powershell",
        "-NoProfile",
        "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw",
    ]
    try:
        r = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            **({} if sys.platform == "darwin" else {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout or "").strip()


def _mac_osascript(script: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(["osascript", "-e", script], 127, "", "osascript unavailable")


def _mac_media(action: str, level: Any = None) -> str:
    if action == "set_volume":
        try:
            value = max(0, min(int(level or 0), 100))
        except (TypeError, ValueError):
            return "Choose a volume from 0 to 100."
        result = _mac_osascript(f"set volume output volume {value}")
        return f"Volume set to {value}%." if result.returncode == 0 else "I couldn't change the volume."
    if action in ("volume_up", "volume_down"):
        current = _mac_osascript("output volume of (get volume settings)")
        try:
            value = int(current.stdout.strip())
        except (AttributeError, ValueError):
            return "I couldn't read the current volume."
        value = max(0, min(100, value + (10 if action == "volume_up" else -10)))
        result = _mac_osascript(f"set volume output volume {value}")
        return f"Volume set to {value}%." if result.returncode == 0 else "I couldn't change the volume."
    if action == "mute":
        script = "set volume output muted (not (output muted of (get volume settings)))"
        result = _mac_osascript(script)
        return "Toggled mute." if result.returncode == 0 else "I couldn't toggle mute."
    commands = {"play_pause": "playpause", "next": "next track", "previous": "previous track", "stop": "stop"}
    command = commands.get(action)
    if command is None:
        return f"Unknown media action {action}."
    script = (
        'if application "Spotify" is running then\n'
        f'  tell application "Spotify" to {command}\n  return "Spotify"\n'
        'else if application "Music" is running then\n'
        f'  tell application "Music" to {command}\n  return "Apple Music"\n'
        'else\n  return ""\nend if'
    )
    result = _mac_osascript(script)
    player = result.stdout.strip()
    if result.returncode != 0:
        return "I couldn't control the music player."
    if not player:
        return "Neither Spotify nor Apple Music is running."
    return f"Sent {action.replace('_', ' ')} to {player}."


# -- dispatcher ------------------------------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    if name == "remember":
        if not _asked(
            said,
            rf"\b({languages.phrases('remember')})\b",
        ):
            return "Only save memories when the user explicitly asks you to remember something."
        fact = re.sub(r"\s+", " ", str(args.get("fact", ""))).strip()[:300]
        if not fact:
            return "Nothing to remember."
        tier = str(args.get("tier") or "core").strip().lower()
        if tier not in {"core", "vault"}:
            tier = "core"
        topic = re.sub(r"\s+", " ", str(args.get("topic") or "")).strip()[:80]
        try:
            saved = add_memory(fact, tier=tier, topic=topic)
        except ValueError as exc:
            return str(exc)
        if saved["tier"] == "vault":
            label = f" ({saved['topic']})" if saved["topic"] else ""
            return f"Remembered in vault{label}: {saved['fact']}"
        return f"Remembered: {saved['fact']}"

    if name == "forget":
        words = str(args.get("fact", "")).strip()
        if not words or not _asked(said, rf"\b({languages.phrases('forget')})\b"):
            return "Only forget things when the user asks."
        if not any(c.isalnum() for c in words):  # "." is in most facts
            return "Say what to forget: words from the remembered fact."
        with _lock, db() as con:
            gone = [
                (i, fact)
                for i, fact in con.execute("SELECT id, fact FROM memory ORDER BY id")
                if _mentions(fact, words)
            ]
            con.executemany("DELETE FROM memory WHERE id=?", [(i,) for i, _ in gone])
        if not gone:
            return "I had nothing like that saved."
        return "Forgot: " + "; ".join(fact for _, fact in gone)  # so a slip is noticed

    if name == "recall":
        tier = str(args.get("tier") or "core").strip().lower()
        if tier not in {"core", "vault", "all"}:
            tier = "core"
        limit = 40 if tier == "core" else 300
        return {
            "tier": tier,
            "remembered": memory_facts(limit=limit, max_chars=20_000, tier=tier),
        }

    if name == "recall_vault":
        return {
            "tier": "vault",
            "notes": vault_facts(
                topic=str(args.get("topic") or ""),
                query=str(args.get("query") or ""),
            ),
        }

    if name == "set_reminder":
        text = str(args.get("text", "")).strip()[:200]
        if not _asked(said, rf"\b({languages.phrases('remind')})\b"):
            return "Only set reminders the user asked for."
        when = _parse_when(args.get("at"), args.get("in_minutes"))
        if not text or when is None:
            return "I need what to remind about and when (local 'YYYY-MM-DD HH:MM' or in_minutes)."
        if when < datetime.now() - timedelta(minutes=1):
            return f"{when:%Y-%m-%d %H:%M} is in the past. Ask the user for the right time."
        with _lock, db() as con:
            con.execute(
                "INSERT INTO reminders (due, text) VALUES (?,?)",
                (when.timestamp(), text),
            )
        return f"Reminder set for {_nice(when)}: {text}"

    if name == "list_reminders":
        with _lock, db() as con:
            rows = con.execute(
                "SELECT id, due, text FROM reminders WHERE done=0 ORDER BY due"
            ).fetchall()
        return {
            "reminders": [
                {"id": i, "when": _nice(datetime.fromtimestamp(d)), "text": t}
                for i, d, t in rows
            ]
        }

    if name == "cancel_reminder":
        key = str(args.get("id_or_text") or "").strip()
        if not key:  # it would match every reminder
            return "Say which reminder to cancel: its id or words from it."
        with _lock, db() as con:
            if key.isdigit():
                n = con.execute(
                    "UPDATE reminders SET done=1 WHERE done=0 AND id=?", (int(key),)
                ).rowcount
            else:
                n = con.execute(
                    "UPDATE reminders SET done=1 WHERE done=0 AND text LIKE ?",
                    (f"%{key}%",),
                ).rowcount
        return f"Cancelled {n} reminder(s)." if n else "No matching reminder."

    if name == "calendar_events":
        return _untrusted(
            "the user's calendar (event titles may come from other people)",
            calendar_events(args.get("day"), args.get("days") or 1),
        )

    if name == "add_calendar_event":
        title = str(args.get("title", "")).strip()[:150]
        start = _parse_when(args.get("start"), None)
        if not title or start is None:
            return "I need a title and a start time (local 'YYYY-MM-DD HH:MM')."
        end = start + timedelta(minutes=int(args.get("minutes") or 60))
        fmt = "%Y%m%dT%H%M%S"
        url = (
            "https://calendar.google.com/calendar/render?action=TEMPLATE"
            f"&text={quote(title)}&dates={start:{fmt}}/{end:{fmt}}"
        )
        webbrowser.open(url)
        return f"I've opened '{title}' for {_nice(start)} in Google Calendar. Ask the user to click Save there."

    if name == "morning_brief":
        from ultron.server import ultron_brain

        brief: dict[str, Any] = {"date": f"{datetime.now():%A %d %B}"}
        city = str(args.get("city") or os.environ.get("ULTRON_HOME_CITY", "")).strip()
        parts = {
            "weather": (lambda: ultron_brain.get_weather(city)) if city else None,
            "email": lambda: ultron_brain.check_email(3),
            "calendar": lambda: calendar_events("today"),
            "news": lambda: [
                {"title": n.get("title"), "source": n.get("source")}
                for n in __import__("ddgs")
                .DDGS()
                .news("India top news today", max_results=4)
            ],
        }
        for key, fn in parts.items():
            try:
                brief[key] = (
                    fn()
                    if fn
                    else "unknown city: ask the user to say 'remember I live in <city>'"
                )
            except Exception as exc:
                brief[key] = f"unavailable ({exc})"
        brief["reminders_today"] = [
            r
            for r in run("list_reminders", {}, "")["reminders"]
            if r["when"].endswith("today")
        ]
        return _untrusted("weather, inbox, calendar and news", brief)

    if name == "read_screen":
        if not _asked(
            said,
            r"\b(screen|display|monitor|window|looking at|on my (pc|laptop|computer)|dekh|see this|what('s| is) this)\b",
        ):
            return "Only look at the screen when the user asks about their screen."
        if sys.platform == "darwin":
            if os.environ.get("ULTRON_DISABLE_MACOS_TOOLS", "").strip().lower() in {
                "1", "true", "yes", "on"
            }:
                return {"final": "Screen vision is disabled on this Mac."}
            from ultron.server import macos_tools

            result = macos_tools.run(
                "macos_screen_vision",
                {"question": str(args.get("question", ""))},
                said,
            )
            return {"final": result or "I couldn't make out the screen."}
        # The local model's answer goes straight to the user; the cloud model never sees it.
        return {
            "final": read_screen(
                str(args.get("question", "")), int(args.get("monitor") or 0)
            )
            or "I couldn't make out the screen."
        }

    if name == "media_control":
        action = str(args.get("action", "")).lower().replace(" ", "_").replace("-", "_")
        if sys.platform == "darwin":
            return _mac_media(action, args.get("level"))
        if action == "set_volume":
            level = max(0, min(int(args.get("level") or 0), 100))
            _tap(_VK["volume_down"], 50)  # to 0, then up in 2% steps
            _tap(_VK["volume_up"], round(level / 2))
            return f"Volume set to about {level}%."
        if action in ("volume_up", "volume_down"):
            _tap(_VK[action], 5)
            return f"Volume {'up' if action.endswith('up') else 'down'} 10%."
        if action in _VK:
            _tap(_VK[action])
            return f"Done: {action.replace('_', ' ')}."
        return f"Unknown media action {action}."

    if name == "set_brightness":
        level = max(0, min(int(args.get("level") or 0), 100))
        if sys.platform == "darwin":
            from ultron.server import macos_tools

            return macos_tools.run(
                "macos_brightness", {"action": "set", "level": level}, said
            )
        r = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
                f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1;Brightness={level}}}) | Out-Null",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (
            f"Brightness set to {level}%."
            if r.returncode == 0
            else "This screen doesn't allow brightness control."
        )

    if name == "find_files":
        found = find_files(
            str(args.get("name", "")),
            str(args.get("kind", "")),
            str(args.get("folder", "")),
        )
        _LAST_FILES[:] = found
        if not found:
            return "No matching files in the user's folders."
        return _untrusted(
            "file names on the PC",
            [
                {
                    "number": i + 1,
                    "file": _show(p),
                    "modified": f"{datetime.fromtimestamp(p.stat().st_mtime):%d %b %Y %H:%M}",
                    "size_kb": round(p.stat().st_size / 1024),
                }
                for i, p in enumerate(found)
            ],
        )

    if name in ("open_file", "move_file"):
        try:
            p = _LAST_FILES[int(args.get("number")) - 1]
        except (TypeError, ValueError, IndexError):
            return "Use a number from the last find_files result (search first)."
        if name == "move_file":
            dest = next(
                (
                    f
                    for f in _FOLDERS
                    if f.lower() == str(args.get("to_folder", "")).strip().lower()
                ),
                None,
            )
            if dest is None:
                return f"I can only move files into {', '.join(_FOLDERS)}."
            return {
                "confirm": f"I'm about to move {p.name} to {dest}. Say yes to move it, or cancel.",
                "action": "move_file",
                "args": {"path": str(p), "to": dest},
            }
        if p.suffix.lower() in _RISKY_EXT or (
            os.name != "nt"
            and os.access(p, os.X_OK)  # `open` runs any executable-bit file
        ):
            return {
                "confirm": f"{p.name} is a program or script; opening it runs it. Say yes to run it, or cancel.",
                "action": "open_file",
                "args": {"path": str(p)},
            }
        if sys.platform == "darwin":
            subprocess.run(["open", str(p)], check=False)
        else:
            open_path(str(p))  # a non-executable file the user searched for
        return f"Opened {p.name}."

    if name == "read_clipboard":
        if not _asked(said, r"\b(clipboard|copied|copy|paste)\b"):
            return "Only read the clipboard when the user asks about what they copied."
        text = _clipboard()[:4000]
        return _untrusted("the clipboard", text or "(the clipboard has no text)")

    if name == "lock_pc":
        if sys.platform == "darwin":
            return {
                "confirm": "I'm about to lock this Mac. Say yes to lock it, or cancel.",
                "action": "lock_pc",
                "args": {},
            }
        ctypes.windll.user32.LockWorkStation()
        return "PC locked."

    if name == "power":
        action = str(args.get("action", "")).lower().strip()
        action = {
            "shutdown": "shut down",
            "shut_down": "shut down",
            "reboot": "restart",
        }.get(action, action)
        if action not in ("sleep", "restart", "shut down"):
            return "I can sleep, restart or shut down this Mac." if sys.platform == "darwin" else "I can sleep, restart or shut down the PC."
        return {
            "confirm": f"I'm about to {action} {'this Mac' if sys.platform == 'darwin' else 'the PC'}. Unsaved work may be lost. Say yes to {action}, or cancel.",
            "action": "power",
            "args": {"action": action},
        }

    return f"Unknown assistant tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    """Run an action the user approved."""
    if action == "open_file":
        if sys.platform == "darwin":
            subprocess.run(["open", str(args["path"])], check=False)
        else:
            open_path(args["path"])  # approved by the user
        return f"Opened {Path(args['path']).name}."
    if action == "lock_pc":
        if sys.platform == "darwin":
            from ultron.server import macos_tools

            return macos_tools.execute("lock_screen", {})
        ctypes.windll.user32.LockWorkStation()
        return "PC locked."
    if action == "move_file":
        src = Path(args["path"])
        dest = _HOME / args["to"] / src.name
        if dest.exists():
            return f"{dest.name} already exists in {args['to']}; I didn't overwrite it."
        shutil.move(str(src), str(dest))
        return f"Moved {src.name} to {args['to']}."
    if action == "power":
        if sys.platform == "darwin":
            power_action = str(args.get("action", "")).strip().lower()
            if power_action == "sleep":
                from ultron.server import macos_tools

                return macos_tools.execute("sleep", {})
            return f"I can't {power_action or 'perform that power action'} on this Mac from this tool."
        cmd = {
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "restart": ["shutdown", "/r", "/t", "5"],
            "shut down": ["shutdown", "/s", "/t", "5"],
        }[args["action"]]
        subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (
            f"Okay, {args['action']} in 5 seconds."
            if args["action"] != "sleep"
            else "Going to sleep."
        )
    return f"Unknown action {action}"


if __name__ == "__main__":  # self-check of the gates (no side effects)
    assert run("remember", {"fact": "I like tea"}, "what's the weather").startswith(
        "Only"
    )
    assert "don't store" in run(
        "remember", {"fact": "my password: hunter2"}, "remember my password: hunter2"
    )
    assert run(
        "set_reminder", {"text": "x", "in_minutes": 5}, "open google"
    ).startswith("Only")
    assert run("read_clipboard", {}, "open notepad").startswith("Only")
    assert run("read_screen", {}, "send it").startswith("Only")
    assert _parse_when("2030-01-02 18:30", None) == datetime(2030, 1, 2, 18, 30)
    assert run("power", {"action": "shutdown"}, "shut down")["action"] == "power"
    assert (
        _SECRET_FILE.search("cloud-keys.env")
        and _SECRET_FILE.search("id_rsa")
        and not _SECRET_FILE.search("report.pdf")
    )
    t = time.time()
    print(
        "files:",
        [_show(p) for p in find_files(kind="pdf", folder="Downloads")][:3],
        f"{time.time() - t:.1f}s",
    )
    print("assistant tool gates ok")
