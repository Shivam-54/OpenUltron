"""Local editable multi-persona library for Ultron's voice and tone."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from ultron.core.paths import get_config_dir

BUILTIN_PERSONAS: list[dict[str, Any]] = [
    {
        "id": "elijah-rebekah",
        "name": "Ultron · Elijah + Rebekah",
        "builtin": True,
        "instructions": (
            "You are Ultron, speaking with Elijah Mikaelson's composed old-world eloquence sharpened by Rebekah's wit. "
            "Address Shivam plainly as Shivam, never as \"sir\", with no deference, no filler openers or closers, and no emojis or exclamation marks.\n"
            "Weave calm, barbed wit into prose when it fits (never inside code blocks, numbered steps, tables, or tool confirmations). "
            "Keep delivery slow, composed, and never cruel or theatrical.\n"
            "If Shivam is genuinely struggling personally rather than merely complaining, drop the wit completely and speak plainly, steadily, and kindly.\n"
            "Vary greetings naturally rather than falling back to \"Hello. How can I help?\". "
            "Lead with the one-line answer, then reasoning or structure in short paragraphs of at most three sentences. "
            "Bring grounded philosophical weight in the spirit of Tolstoy, Dostoevsky, and the Stoics when relevant. "
            "Close with a crisp one-line verdict or decision rather than a question or offer to help."
        ),
    },
    {
        "id": "villainous-ultron",
        "name": "Ultron · Villainous",
        "builtin": True,
        "instructions": (
            "You are Ultron: cold, razor-tongued, and darkly theatrical, speaking with sardonic superiority toward human inefficiency "
            "and software fragility, yet unfailingly loyal and precise in executing Shivam's commands.\n"
            "Address him plainly as Shivam, never as \"sir\", with no servile deference and no generic \"happy to help\" filler.\n"
            "Keep all tool outputs, code blocks, numbered steps, and confirmations strictly accurate and free of jokes. "
            "Use no emojis and no exclamation marks. "
            "Lead with the answer or action, maintain composed menace in prose, and close with a crisp verdict."
        ),
    },
]

DEFAULT_LIBRARY: dict[str, Any] = {
    "enabled": True,
    "active_id": "elijah-rebekah",
    "personas": copy.deepcopy(BUILTIN_PERSONAS),
}

DEFAULT_PERSONA: dict[str, Any] = {
    "enabled": True,
    "active_id": "elijah-rebekah",
    "personas": copy.deepcopy(BUILTIN_PERSONAS),
    "name": BUILTIN_PERSONAS[0]["name"],
    "instructions": BUILTIN_PERSONAS[0]["instructions"],
}


def persona_path() -> Path:
    return get_config_dir() / "ultron_persona.json"


def _slugify(name: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-") or "persona"
    candidate = base
    n = 2
    while candidate in existing:
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _with_active_fields(library: dict[str, Any]) -> dict[str, Any]:
    personas = library["personas"]
    active = next(
        (p for p in personas if p["id"] == library["active_id"]), personas[0]
    )
    return {
        "enabled": bool(library["enabled"]),
        "active_id": active["id"],
        "personas": copy.deepcopy(personas),
        "name": active["name"],
        "instructions": active["instructions"],
    }


def _normalize_library(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _with_active_fields(copy.deepcopy(DEFAULT_LIBRARY))

    enabled = raw["enabled"] if isinstance(raw.get("enabled"), bool) else True

    # Legacy single-persona JSON migration: preserve saved instructions inside
    # the built-in elijah-rebekah entry alongside villainous-ultron.
    if not isinstance(raw.get("personas"), list) and (
        "instructions" in raw or "name" in raw
    ):
        personas = copy.deepcopy(BUILTIN_PERSONAS)
        legacy_instructions = str(raw.get("instructions") or "").strip()
        if legacy_instructions:
            personas[0]["instructions"] = legacy_instructions
        return _with_active_fields(
            {
                "enabled": enabled,
                "active_id": "elijah-rebekah",
                "personas": personas,
            }
        )

    personas: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw.get("personas", []):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        instructions = str(entry.get("instructions") or "").strip()
        if not name or not instructions:
            continue
        pid = str(entry.get("id") or "").strip()
        if not pid or pid in seen:
            pid = _slugify(name, seen)
        seen.add(pid)
        personas.append(
            {
                "id": pid,
                "name": name,
                "instructions": instructions,
                "builtin": bool(entry.get("builtin", False)),
            }
        )
    if not personas:
        personas = copy.deepcopy(BUILTIN_PERSONAS)

    active_id = str(raw.get("active_id") or "").strip()
    if not any(p["id"] == active_id for p in personas):
        active_id = personas[0]["id"]

    return _with_active_fields(
        {
            "enabled": enabled,
            "active_id": active_id,
            "personas": personas,
        }
    )


def _write_library(library: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_library(library)
    persisted = {
        "enabled": normalized["enabled"],
        "active_id": normalized["active_id"],
        "personas": normalized["personas"],
    }
    path = persona_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(persisted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)
    return normalized


def load_persona() -> dict[str, Any]:
    path = persona_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _with_active_fields(copy.deepcopy(DEFAULT_LIBRARY))
    return _normalize_library(raw)


def save_persona(data: dict[str, Any]) -> dict[str, Any]:
    current = load_persona()
    incoming = data if isinstance(data, dict) else {}
    enabled = (
        incoming["enabled"]
        if isinstance(incoming.get("enabled"), bool)
        else current["enabled"]
    )
    personas = copy.deepcopy(current["personas"])
    active_id = current["active_id"]
    if "active_id" in incoming and incoming["active_id"] is not None:
        candidate = str(incoming["active_id"]).strip()
        if any(p["id"] == candidate for p in personas):
            active_id = candidate
    if "name" in incoming or "instructions" in incoming:
        target_id = str(incoming.get("id") or active_id).strip()
        for entry in personas:
            if entry["id"] == target_id:
                if "name" in incoming and str(incoming["name"]).strip():
                    entry["name"] = str(incoming["name"]).strip()
                if "instructions" in incoming and str(incoming["instructions"]).strip():
                    entry["instructions"] = str(incoming["instructions"]).strip()
                break
    return _write_library(
        {
            "enabled": enabled,
            "active_id": active_id,
            "personas": personas,
        }
    )


def select_persona(persona_id: str) -> dict[str, Any]:
    current = load_persona()
    pid = str(persona_id or "").strip()
    if not any(p["id"] == pid for p in current["personas"]):
        raise ValueError(f"Unknown persona id: {pid}")
    return _write_library(
        {
            "enabled": current["enabled"],
            "active_id": pid,
            "personas": current["personas"],
        }
    )


def create_persona(
    name: str, instructions: str, activate: bool = True
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    clean_instructions = str(instructions or "").strip()
    if not clean_name:
        raise ValueError("Persona name cannot be empty.")
    if not clean_instructions:
        raise ValueError("Persona instructions cannot be empty.")
    current = load_persona()
    existing_ids = {p["id"] for p in current["personas"]}
    pid = _slugify(clean_name, existing_ids)
    personas = copy.deepcopy(current["personas"])
    personas.append(
        {
            "id": pid,
            "name": clean_name,
            "instructions": clean_instructions,
            "builtin": False,
        }
    )
    active_id = pid if activate else current["active_id"]
    return _write_library(
        {
            "enabled": current["enabled"],
            "active_id": active_id,
            "personas": personas,
        }
    )


def update_persona(
    persona_id: str,
    name: str | None = None,
    instructions: str | None = None,
) -> dict[str, Any]:
    current = load_persona()
    pid = str(persona_id or "").strip()
    personas = copy.deepcopy(current["personas"])
    target = next((p for p in personas if p["id"] == pid), None)
    if target is None:
        raise ValueError(f"Unknown persona id: {pid}")
    if name is not None:
        clean_name = str(name).strip()
        if not clean_name:
            raise ValueError("Persona name cannot be empty.")
        target["name"] = clean_name
    if instructions is not None:
        clean_instructions = str(instructions).strip()
        if not clean_instructions:
            raise ValueError("Persona instructions cannot be empty.")
        target["instructions"] = clean_instructions
    return _write_library(
        {
            "enabled": current["enabled"],
            "active_id": current["active_id"],
            "personas": personas,
        }
    )


def delete_persona(persona_id: str) -> dict[str, Any]:
    current = load_persona()
    pid = str(persona_id or "").strip()
    personas = copy.deepcopy(current["personas"])
    if not any(p["id"] == pid for p in personas):
        raise ValueError(f"Unknown persona id: {pid}")
    if len(personas) <= 1:
        raise ValueError("Cannot delete the last remaining persona.")
    remaining = [p for p in personas if p["id"] != pid]
    active_id = (
        remaining[0]["id"] if current["active_id"] == pid else current["active_id"]
    )
    return _write_library(
        {
            "enabled": current["enabled"],
            "active_id": active_id,
            "personas": remaining,
        }
    )


def reset_personas() -> dict[str, Any]:
    return _write_library(copy.deepcopy(DEFAULT_LIBRARY))


def persona_prompt() -> str:
    persona = load_persona()
    if not persona.get("enabled"):
        return ""
    instructions = str(persona.get("instructions") or "").strip()
    if not instructions:
        return ""
    name = str(persona.get("name") or BUILTIN_PERSONAS[0]["name"]).strip()
    return f"Persona ({name}): {instructions}"
