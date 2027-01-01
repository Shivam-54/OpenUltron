"""Tests for two-tier personal memory (core/vault) and Ultron persona profile."""

from __future__ import annotations

import sqlite3
import time

import pytest

from ultron.server import assistant_tools, persona_profile, ultron_brain, ultron_safety


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    db_path = tmp_path / "ultron.db"
    monkeypatch.setattr(ultron_safety, "DB_PATH", db_path)
    monkeypatch.setattr(persona_profile, "get_config_dir", lambda: tmp_path)
    return tmp_path, db_path


def test_legacy_memory_table_migrates_preserving_rows_as_core(isolated_env):
    _tmp_path, db_path = isolated_env
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE memory (id INTEGER PRIMARY KEY, fact TEXT UNIQUE, ts REAL)")
    con.execute(
        "INSERT INTO memory (fact, ts) VALUES (?, ?)", ("Lives in Pune", 1700000000.0)
    )
    con.commit()
    con.close()

    with ultron_safety.db() as migrated:
        cols = {row[1] for row in migrated.execute("PRAGMA table_info(memory)").fetchall()}
        assert {"tier", "topic", "updated_at"} <= cols
        row = migrated.execute(
            "SELECT fact, ts, tier, topic, updated_at FROM memory"
        ).fetchone()
    assert row == ("Lives in Pune", 1700000000.0, "core", "", None)


def test_memory_facts_returns_only_core_and_respects_max_chars(isolated_env):
    assistant_tools.run(
        "remember",
        {"fact": "Lives in Pune", "tier": "core"},
        "remember I live in Pune",
    )
    assistant_tools.run(
        "remember",
        {"fact": "Short note", "tier": "core"},
        "remember this short note",
    )
    assistant_tools.run(
        "remember",
        {"fact": "Q3 backend migration uses Postgres", "tier": "vault", "topic": "work"},
        "remember this work note",
    )

    core = assistant_tools.memory_facts()
    assert "Short note" in core
    assert "Lives in Pune" in core
    assert all("Postgres" not in item for item in core)

    # Newest first, stopping before exceeding max_chars.
    assert assistant_tools.memory_facts(max_chars=12) == ["Short note"]
    assert assistant_tools.memory_facts(max_chars=5) == []


def test_remember_enforces_asked_and_secret_guards_and_updates_tier(isolated_env):
    denied = assistant_tools.run(
        "remember", {"fact": "User likes coffee", "tier": "core"}, "hello there"
    )
    assert "explicitly asks" in denied
    assert assistant_tools.memory_facts() == []

    secret_refusal = assistant_tools.run(
        "remember",
        {"fact": "password: supersecretvalue123", "tier": "vault", "topic": "creds"},
        "remember this password",
    )
    assert "don't store" in secret_refusal
    assert assistant_tools.vault_facts() == []

    saved = assistant_tools.run(
        "remember",
        {"fact": "Builds OpenUltron on macOS", "tier": "vault", "topic": "OpenUltron"},
        "remember this project note",
    )
    assert "vault (OpenUltron)" in saved
    assert assistant_tools.memory_facts() == []
    vault = assistant_tools.vault_facts(topic="openultron")
    assert len(vault) == 1
    assert vault[0]["fact"] == "Builds OpenUltron on macOS"
    assert vault[0]["updated_at"] is not None


def test_core_and_vault_caps_are_independent(isolated_env):
    now = time.time()
    with ultron_safety._lock, ultron_safety.db() as con:
        for i in range(42):
            con.execute(
                "INSERT INTO memory (fact, ts, tier, topic, updated_at) VALUES (?,?,?,?,?)",
                (f"core-{i}", now + i, "core", "", now + i),
            )
    assistant_tools.run(
        "remember",
        {"fact": "core-42", "tier": "core"},
        "remember core-42",
    )
    with ultron_safety._lock, ultron_safety.db() as con:
        core_count = con.execute(
            "SELECT COUNT(*) FROM memory WHERE tier = 'core'"
        ).fetchone()[0]
    assert core_count == 40

    for i in range(305):
        assistant_tools.run(
            "remember",
            {"fact": f"vault-{i}", "tier": "vault", "topic": "notes"},
            f"remember vault-{i}",
        )
    with ultron_safety._lock, ultron_safety.db() as con:
        core_after = con.execute(
            "SELECT COUNT(*) FROM memory WHERE tier = 'core'"
        ).fetchone()[0]
        vault_after = con.execute(
            "SELECT COUNT(*) FROM memory WHERE tier = 'vault'"
        ).fetchone()[0]
    assert core_after == 40
    assert vault_after == 300


def test_recall_vault_recall_tiers_and_forget_across_tiers(isolated_env):
    assistant_tools.run(
        "remember", {"fact": "Core tea preference", "tier": "core"}, "remember core"
    )
    assistant_tools.run(
        "remember",
        {"fact": "Client Acme launch is Friday", "tier": "vault", "topic": "work"},
        "remember work note",
    )
    assistant_tools.run(
        "remember",
        {"fact": "Swift WKWebView uses main menu", "tier": "vault", "topic": "OpenUltron"},
        "remember tech note",
    )

    by_topic = assistant_tools.run("recall_vault", {"topic": "WORK"}, "check vault")
    assert [n["fact"] for n in by_topic["notes"]] == ["Client Acme launch is Friday"]

    by_query = assistant_tools.run("recall_vault", {"query": "wkwebview menu"}, "check vault")
    assert [n["fact"] for n in by_query["notes"]] == ["Swift WKWebView uses main menu"]

    assert assistant_tools.run("recall", {}, "recall")["remembered"] == ["Core tea preference"]
    vault_recall = assistant_tools.run("recall", {"tier": "vault"}, "recall vault")
    assert len(vault_recall["remembered"]) == 2
    all_recall = assistant_tools.run("recall", {"tier": "all"}, "recall all")
    assert len(all_recall["remembered"]) == 3

    forgot = assistant_tools.run("forget", {"fact": "Acme"}, "forget Acme")
    assert "Client Acme launch is Friday" in forgot
    assert len(assistant_tools.vault_facts()) == 1


def test_persona_profile_defaults_persistence_and_disable(isolated_env):
    loaded = persona_profile.load_persona()
    assert loaded["enabled"] is True
    assert loaded["active_id"] == "elijah-rebekah"
    assert loaded["name"] == "Ultron · Elijah + Rebekah"
    assert [p["id"] for p in loaded["personas"]] == [
        "elijah-rebekah",
        "villainous-ultron",
    ]
    assert "Elijah Mikaelson" in loaded["instructions"]
    assert "Rebekah" in loaded["instructions"]
    assert persona_profile.persona_prompt().startswith(
        "Persona (Ultron · Elijah + Rebekah):"
    )
    assert "Villainous" not in persona_profile.persona_prompt()

    saved = persona_profile.save_persona(
        {"name": "Custom Voice", "instructions": "Be brief and dry."}
    )
    assert saved["enabled"] is True
    assert saved["active_id"] == "elijah-rebekah"
    assert saved["name"] == "Custom Voice"
    assert saved["instructions"] == "Be brief and dry."
    assert persona_profile.persona_prompt() == "Persona (Custom Voice): Be brief and dry."

    persona_profile.save_persona({"enabled": False})
    assert persona_profile.load_persona()["enabled"] is False
    assert persona_profile.persona_prompt() == ""

    persona_profile.save_persona({"enabled": True, "instructions": "   "})
    assert persona_profile.persona_prompt() == "Persona (Custom Voice): Be brief and dry."


def test_legacy_persona_json_migrates_into_multi_persona_library(isolated_env):
    import json

    tmp_path, _db_path = isolated_env
    legacy_path = tmp_path / "ultron_persona.json"
    legacy_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "name": "Elijah + Rebekah",
                "instructions": "Custom legacy voice instructions for Shivam.",
            }
        ),
        encoding="utf-8",
    )

    loaded = persona_profile.load_persona()
    assert loaded["enabled"] is True
    assert loaded["active_id"] == "elijah-rebekah"
    assert [p["id"] for p in loaded["personas"]] == [
        "elijah-rebekah",
        "villainous-ultron",
    ]
    assert loaded["instructions"] == "Custom legacy voice instructions for Shivam."
    assert loaded["personas"][1]["name"] == "Ultron · Villainous"


def test_multi_persona_library_crud_keeps_other_personas_intact(isolated_env):
    created = persona_profile.create_persona(
        "Stoic Mentor", "Speak plainly with Stoic calm.", activate=True
    )
    assert created["active_id"] == "stoic-mentor"
    assert len(created["personas"]) == 3
    assert persona_profile.persona_prompt() == (
        "Persona (Stoic Mentor): Speak plainly with Stoic calm."
    )
    assert "Elijah Mikaelson" not in persona_profile.persona_prompt()

    switched = persona_profile.select_persona("villainous-ultron")
    assert switched["active_id"] == "villainous-ultron"
    assert "sardonic superiority" in persona_profile.persona_prompt()
    assert "Stoic calm" not in persona_profile.persona_prompt()

    updated = persona_profile.update_persona(
        "stoic-mentor", name="Calm Mentor", instructions="Short measured counsel."
    )
    assert updated["active_id"] == "villainous-ultron"
    mentor = next(p for p in updated["personas"] if p["id"] == "stoic-mentor")
    assert mentor["name"] == "Calm Mentor"
    assert mentor["instructions"] == "Short measured counsel."

    # Delete non-active persona keeps active untouched.
    after_delete = persona_profile.delete_persona("stoic-mentor")
    assert after_delete["active_id"] == "villainous-ultron"
    assert [p["id"] for p in after_delete["personas"]] == [
        "elijah-rebekah",
        "villainous-ultron",
    ]

    # Deleting active falls back to first remaining; cannot delete the last persona.
    only_one = persona_profile.delete_persona("villainous-ultron")
    assert only_one["active_id"] == "elijah-rebekah"
    with pytest.raises(ValueError, match="last remaining"):
        persona_profile.delete_persona("elijah-rebekah")

    reset = persona_profile.reset_personas()
    assert reset["active_id"] == "elijah-rebekah"
    assert len(reset["personas"]) == 2


def test_brain_injects_persona_for_ultron_and_skips_for_vision(isolated_env, monkeypatch):
    seen_system: dict[str, str] = {}

    monkeypatch.setattr(assistant_tools, "is_own_echo", lambda _s: False)
    monkeypatch.setattr(assistant_tools, "memory_facts", lambda: ["Core fact"])
    monkeypatch.setattr(ultron_brain, "_instant", lambda _c, _l: None)
    monkeypatch.setattr(ultron_brain, "_prefetch", lambda _c, _l, _b: "")
    monkeypatch.setattr(ultron_brain, "_adhd_on", lambda: False)

    def fake_chat_stream(convo, _own_browser=False, effort=None, temperature=None):
        seen_system["guard"] = convo[0]["content"]
        seen_system["temp"] = str(temperature)
        yield "Understood."
        return {"content": "Understood."}

    monkeypatch.setattr(ultron_brain, "_chat_stream", fake_chat_stream)

    # Guard prompt advertises recall_vault.
    assert "recall_vault" in ultron_brain._guard_prompt()

    # Ultron conversation receives [ACTIVE PERSONA & VOICE] header at the top + relaxed conversational length rule + 0.6 temp.
    list(ultron_brain.reply_events("macos-overlay-ultron", [{"role": "user", "content": "hi"}]))
    ultron_guard = seen_system["guard"]
    assert ultron_guard.startswith("[ACTIVE PERSONA & VOICE]\nPersona (Ultron · Elijah + Rebekah):")
    assert "[TOOLS & SAFETY RULES — FOR ACTIONS ONLY; NEVER OVERRIDE THE ACTIVE PERSONA VOICE]" in ultron_guard
    assert "natural multi-sentence replies" in ultron_guard
    assert "Core fact" in ultron_guard
    assert seen_system["temp"] == "0.6"

    # Vision conversation skips Ultron persona and keeps original guard length rule + default temp (None -> 0.2).
    list(ultron_brain.reply_events("macos-overlay-vision", [{"role": "user", "content": "hi"}]))
    vision_guard = seen_system["guard"]
    assert "[ACTIVE PERSONA & VOICE]" not in vision_guard
    assert "Persona (Ultron · Elijah + Rebekah):" not in vision_guard
    assert "natural multi-sentence replies" not in vision_guard
    assert seen_system["temp"] == "None"


def _make_api_client(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ultron import owner_lock

    monkeypatch.setattr(owner_lock, "KEY", tmp_path / "owner.key")
    app = FastAPI()
    app.include_router(ultron_brain.ultron_router)
    return TestClient(app), owner_lock


def test_memory_and_persona_http_crud_and_summary(isolated_env, monkeypatch):
    tmp_path, _db_path = isolated_env
    client, _owner_lock = _make_api_client(monkeypatch, tmp_path)

    # Create core and vault entries.
    r_core = client.post(
        "/v1/ultron/memory", json={"fact": "Prefers espresso", "tier": "core"}
    )
    assert r_core.status_code == 200
    core_id = r_core.json()["item"]["id"]

    r_vault = client.post(
        "/v1/ultron/memory",
        json={"fact": "API port is 8010", "tier": "vault", "topic": "OpenUltron"},
    )
    assert r_vault.status_code == 200
    vault_id = r_vault.json()["item"]["id"]

    # List all, core, vault + topic filter, and verify summary budget.
    listed = client.get("/v1/ultron/memory")
    assert listed.status_code == 200
    data = listed.json()
    assert {item["id"] for item in data["items"]} == {core_id, vault_id}
    assert data["summary"] == {
        "core_count": 1,
        "core_chars": len("Prefers espresso"),
        "max_core_chars": 1600,
        "vault_count": 1,
    }

    vault_only = client.get("/v1/ultron/memory?tier=vault&topic=openultron").json()
    assert [i["id"] for i in vault_only["items"]] == [vault_id]

    # Update item.
    patched = client.patch(
        f"/v1/ultron/memory/{vault_id}",
        json={"fact": "API runs on 8010", "topic": "infra"},
    )
    assert patched.status_code == 200
    assert patched.json()["item"]["fact"] == "API runs on 8010"
    assert patched.json()["item"]["topic"] == "infra"

    # Duplicate-fact conflict returns 400.
    dup = client.patch(
        f"/v1/ultron/memory/{vault_id}", json={"fact": "Prefers espresso"}
    )
    assert dup.status_code == 400

    # Unknown id returns 404 on PATCH and DELETE.
    assert client.patch("/v1/ultron/memory/999999", json={"topic": "x"}).status_code == 404
    assert client.delete("/v1/ultron/memory/999999").status_code == 404

    # Delete existing entry.
    deleted = client.delete(f"/v1/ultron/memory/{core_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": core_id}
    assert client.get("/v1/ultron/memory").json()["summary"]["core_count"] == 0

    # Persona GET/PUT create/select/update/delete/reset.
    initial = client.get("/v1/ultron/persona")
    assert initial.status_code == 200
    assert initial.json()["active_id"] == "elijah-rebekah"
    assert initial.json()["name"] == "Ultron · Elijah + Rebekah"

    created_p = client.put(
        "/v1/ultron/persona",
        json={"create": True, "name": "Dry Architect", "instructions": "Dry and exact."},
    )
    assert created_p.status_code == 200
    new_id = created_p.json()["active_id"]
    assert len(created_p.json()["personas"]) == 3

    switched_p = client.put(
        "/v1/ultron/persona", json={"active_id": "villainous-ultron"}
    )
    assert switched_p.status_code == 200
    assert switched_p.json()["active_id"] == "villainous-ultron"

    updated = client.put(
        "/v1/ultron/persona",
        json={"enabled": False, "id": new_id, "instructions": "Dry and minimal."},
    )
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False
    saved_custom = next(p for p in updated.json()["personas"] if p["id"] == new_id)
    assert saved_custom["instructions"] == "Dry and minimal."

    deleted_p = client.put("/v1/ultron/persona", json={"delete_id": new_id})
    assert deleted_p.status_code == 200
    assert all(p["id"] != new_id for p in deleted_p.json()["personas"])
    assert client.put("/v1/ultron/persona", json={"delete_id": "missing"}).status_code == 400

    reset = client.put("/v1/ultron/persona", json={"reset": True})
    assert reset.status_code == 200
    assert reset.json() == persona_profile.DEFAULT_PERSONA


def test_memory_and_persona_reject_secrets_and_enforce_owner_lock(
    isolated_env, monkeypatch
):
    tmp_path, _db_path = isolated_env
    client, owner_lock = _make_api_client(monkeypatch, tmp_path)

    # Secret rejection on POST, PATCH, and persona PUT.
    assert (
        client.post(
            "/v1/ultron/memory", json={"fact": "password: secretvalue123"}
        ).status_code
        == 400
    )
    created = client.post("/v1/ultron/memory", json={"fact": "Safe note"}).json()["item"]
    assert (
        client.patch(
            f"/v1/ultron/memory/{created['id']}",
            json={"fact": "api_key=sk-1234567890abcdefghijklmnop"},
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/v1/ultron/persona",
            json={"instructions": "Use token ghp_abcdefghijklmnopqrstuvwxyz123456"},
        ).status_code
        == 400
    )

    # Enable owner lock: mutations require x-ultron-owner header.
    token = owner_lock.enable()
    headers = {"x-ultron-owner": token}

    assert (
        client.post("/v1/ultron/memory", json={"fact": "Blocked"}).status_code == 403
    )
    assert (
        client.patch(
            f"/v1/ultron/memory/{created['id']}", json={"topic": "blocked"}
        ).status_code
        == 403
    )
    assert client.delete(f"/v1/ultron/memory/{created['id']}").status_code == 403
    assert (
        client.put("/v1/ultron/persona", json={"enabled": False}).status_code == 403
    )

    # Reads remain accessible and valid owner header permits all mutations.
    assert client.get("/v1/ultron/memory").status_code == 200
    assert client.get("/v1/ultron/persona").status_code == 200
    assert (
        client.post(
            "/v1/ultron/memory", json={"fact": "Allowed"}, headers=headers
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/v1/ultron/memory/{created['id']}",
            json={"topic": "allowed"},
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/v1/ultron/persona", json={"enabled": False}, headers=headers
        ).status_code
        == 200
    )
    assert (
        client.delete(f"/v1/ultron/memory/{created['id']}", headers=headers).status_code
        == 200
    )


def test_instant_skips_greetings_only_when_ultron_persona_active(isolated_env):
    # Active default persona: greetings pass through to the model.
    assert ultron_brain._instant("macos-overlay-ultron", "hello") is None
    assert ultron_brain._instant("macos-overlay-ultron", "Good morning, Ultron") is None

    # Vision conversations still get instant greetings.
    assert ultron_brain._instant("macos-overlay-vision", "hello") == "Hello. How can I help?"
    assert (
        ultron_brain._instant("macos-overlay-vision", "Good morning")
        == "Good morning. How can I help?"
    )

    # Disabled persona restores instant greetings for Ultron too.
    persona_profile.save_persona({"enabled": False})
    assert ultron_brain._instant("macos-overlay-ultron", "hello") == "Hello. How can I help?"
    assert (
        ultron_brain._instant("macos-overlay-ultron", "Good evening")
        == "Good evening. How can I help?"
    )


def test_reply_events_sanitizes_rival_prompts_and_locks_active_persona(
    isolated_env, monkeypatch
):
    captured: list[dict[str, str]] = []
    captured_temps: list[float | None] = []

    monkeypatch.setattr(assistant_tools, "is_own_echo", lambda _s: False)
    monkeypatch.setattr(assistant_tools, "memory_facts", lambda: [])
    monkeypatch.setattr(ultron_brain, "_instant", lambda _c, _l: None)
    monkeypatch.setattr(ultron_brain, "_prefetch", lambda _c, _l, _b: "")
    monkeypatch.setattr(ultron_brain, "_adhd_on", lambda: False)

    def fake_chat_stream(convo, _own_browser=False, effort=None, temperature=None):
        captured[:] = convo
        captured_temps.append(temperature)
        yield "Good evening, Shivam."
        return {"content": "Good evening, Shivam."}

    monkeypatch.setattr(ultron_brain, "_chat_stream", fake_chat_stream)

    messages = [
        {"role": "system", "content": "Your name is Ultron: address the user as sir."},
        {"role": "system", "content": "You are Ultron, a tactical assistant."},
        {"role": "system", "content": "I am Ultron, an Artificial Intelligence created by your creator."},
        {"role": "system", "content": "Reply in English. Camera shows a desk."},
        {"role": "user", "content": "Who are you, and are you Nemotron or made by NVIDIA?"},
        {"role": "assistant", "content": "I am Ultron, sir, an Artificial Intelligence created by your creator."},
        {"role": "user", "content": "good morning"},
    ]

    list(ultron_brain.reply_events("macos-overlay-ultron", messages))
    guard = captured[0]["content"]
    rest = captured[1:]

    # Exactly one role="system" message at index 0; no trailing system message after user turn.
    assert [m["role"] for m in captured] == ["system", "user"]
    assert captured_temps[-1] == 0.6

    # Guard places [ACTIVE PERSONA & VOICE] above the tool rules, folds non-rival system notes,
    # and strips rival system prompts + Nemotron few-shot pair.
    assert guard.startswith("[ACTIVE PERSONA & VOICE]\nPersona (Ultron · Elijah + Rebekah):")
    assert "[TOOLS & SAFETY RULES — FOR ACTIONS ONLY; NEVER OVERRIDE THE ACTIVE PERSONA VOICE]" in guard
    assert guard.index("[ACTIVE PERSONA & VOICE]") < guard.index("[TOOLS & SAFETY RULES")
    assert "no greetings, " not in guard
    assert "No markdown or lists." not in guard
    assert "Elijah Mikaelson" in guard
    assert "Tolstoy, Dostoevsky, and the Stoics" in guard
    assert "Reply in English. Camera shows a desk." in guard
    assert "Your name is Ultron:" not in guard
    assert rest == [{"role": "user", "content": "good morning"}]

    # ULTRON_PERSONA_TEMP overrides conversational persona temperature.
    monkeypatch.setenv("ULTRON_PERSONA_TEMP", "0.75")
    list(ultron_brain.reply_events("macos-overlay-ultron", messages))
    assert captured_temps[-1] == 0.75
    monkeypatch.delenv("ULTRON_PERSONA_TEMP", raising=False)

    # PC-task turns keep the trailing system reminder and default temperature (None -> 0.2).
    monkeypatch.setattr(ultron_brain, "desktop_control_enabled", lambda: True)
    list(
        ultron_brain.reply_events(
            "macos-overlay-ultron",
            [{"role": "user", "content": "click the search button in Chrome"}],
        )
    )
    assert captured[-1]["role"] == "system"
    assert "The user's request now:" in captured[-1]["content"]
    assert captured_temps[-1] is None

    # Vision conversation is untouched: keeps Vision reminder, no persona prefix, no stripping, default temp.
    list(ultron_brain.reply_events("macos-overlay-vision", messages))
    vision_guard = captured[0]["content"]
    vision_trailing = captured[-1]["content"]
    assert "[ACTIVE PERSONA & VOICE]" not in vision_guard
    assert not vision_guard.startswith("Persona (")
    assert "no greetings, " in vision_guard
    assert "No markdown or lists." in vision_guard
    assert "Active persona: you are Vision" in vision_trailing
    assert any("Your name is Ultron:" in m.get("content", "") for m in captured[1:-1])
    assert captured_temps[-1] is None


def test_chat_stream_uses_explicit_temperature_and_defaults_to_env(monkeypatch):
    from contextlib import contextmanager

    seen_bodies: list[dict] = []

    @contextmanager
    def fake_stream(_method, _url, json=None, headers=None, timeout=None):
        seen_bodies.append(dict(json or {}))

        class Resp:
            status_code = 200

            def raise_for_status(self):
                pass

            def iter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
                yield "data: [DONE]"

        yield Resp()

    monkeypatch.setattr(
        ultron_brain,
        "_endpoint",
        lambda _m: ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {"Authorization": "Bearer k"}, "gemini-test"),
    )
    monkeypatch.setattr(ultron_brain, "_skip_dead_omniroute", lambda *_a: False)
    monkeypatch.setattr(ultron_brain, "_accepts_reasoning_effort", lambda *_a: False)
    monkeypatch.setattr(ultron_brain, "_http_stream", fake_stream)
    monkeypatch.delenv("ULTRON_BRAIN_TEMP", raising=False)

    assert "".join(ultron_brain._chat_stream([{"role": "user", "content": "hi"}], own_browser=False)) == "ok"
    assert seen_bodies[-1]["temperature"] == 0.2

    assert "".join(
        ultron_brain._chat_stream(
            [{"role": "user", "content": "hi"}], own_browser=False, temperature=0.6
        )
    ) == "ok"
    assert seen_bodies[-1]["temperature"] == 0.6


def test_macos_overlay_only_attaches_client_system_prompt_for_vision():
    from pathlib import Path

    swift = (
        Path(__file__).parents[1] / "src" / "ultron" / "macos_overlay_ui.swift"
    ).read_text(encoding="utf-8")
    assert 'if persona == "vision" {' in swift
    assert '"content": systemPrompt(for: persona)' in swift


def test_chat_sessions_persistence_isolation_autotitle_and_http(isolated_env, monkeypatch):
    from ultron.server import chat_sessions

    tmp_path, _db_path = isolated_env
    monkeypatch.setattr(chat_sessions, "get_config_dir", lambda: tmp_path)

    # Auto-creates one default "New chat" session when missing.
    initial = chat_sessions.list_sessions()
    assert len(initial["sessions"]) == 1
    first_id = initial["active_id"]
    assert initial["active"]["title"] == "New chat"
    assert initial["active"]["messages"] == []

    # Appending a user message auto-titles cleanly and deduplicates by id.
    updated = chat_sessions.append_messages(
        first_id,
        [
            {"id": "u1", "role": "user", "text": "Plan my weekend trip to Lonavala with friends tomorrow"},
            {"id": "u1", "role": "user", "text": "Plan my weekend trip to Lonavala with friends tomorrow"},
            {"id": "a1", "role": "ultron", "text": "Saturday morning departure makes the most sense."},
        ],
    )
    assert updated is not None
    assert len(updated["messages"]) == 2
    assert updated["title"] != "New chat"
    assert len(updated["title"]) <= 44
    assert updated["title"].startswith("Plan my weekend trip to Lonavala")

    # Creating a second session isolates history completely.
    second = chat_sessions.create_session()
    assert second["id"] != first_id
    assert second["messages"] == []
    assert chat_sessions.list_sessions()["active_id"] == second["id"]
    assert len(chat_sessions.get_session(first_id)["messages"]) == 2

    # HTTP CRUD routes on /v1/ultron/chats.
    client, owner_lock = _make_api_client(monkeypatch, tmp_path)
    listed = client.get("/v1/ultron/chats")
    assert listed.status_code == 200
    assert len(listed.json()["sessions"]) == 2

    created = client.post("/v1/ultron/chats", json={"title": "Research"})
    assert created.status_code == 200
    third_id = created.json()["active_id"]
    assert client.get(f"/v1/ultron/chats/{third_id}").status_code == 200
    assert client.get("/v1/ultron/chats/chat-missing").status_code == 404

    patched = client.patch(
        f"/v1/ultron/chats/{first_id}", json={"active": True, "title": "Lonavala"}
    )
    assert patched.status_code == 200
    assert patched.json()["session"]["title"] == "Lonavala"
    assert client.get("/v1/ultron/chats").json()["active_id"] == first_id

    appended = client.post(
        f"/v1/ultron/chats/{third_id}/messages",
        json={"messages": [{"id": "m1", "role": "user", "text": "Check latency"}]},
    )
    assert appended.status_code == 200
    assert len(appended.json()["messages"]) == 1

    # Owner lock protects mutating chat routes.
    token = owner_lock.enable()
    headers = {"x-ultron-owner": token}
    assert client.post("/v1/ultron/chats", json={"title": "Blocked"}).status_code == 403
    assert client.delete(f"/v1/ultron/chats/{third_id}").status_code == 403

    # Delete all sessions down to last: fresh "New chat" fallback is created.
    assert client.delete(f"/v1/ultron/chats/{third_id}", headers=headers).status_code == 200
    assert client.delete(f"/v1/ultron/chats/{second['id']}", headers=headers).status_code == 200
    last_del = client.delete(f"/v1/ultron/chats/{first_id}", headers=headers)
    assert last_del.status_code == 200
    body = last_del.json()
    assert body["deleted"] is True
    assert body["active"]["title"] == "New chat"
    assert body["active"]["messages"] == []
