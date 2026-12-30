from types import SimpleNamespace

from ultron.server import assistant_tools, ultron_brain


def _tool(name):
    return {"type": "function", "function": {"name": name, "description": name}}


def _fake_modules(monkeypatch):
    pc = SimpleNamespace(TOOLS=[_tool(n) for n in (
        "open_app", "close_app", "startup_apps", "set_startup_app", "clean_temp_files",
        "open_website", "system_status",
    )])
    assistant = SimpleNamespace(TOOLS=[_tool(n) for n in (
        "media_control", "set_brightness", "lock_pc", "read_clipboard", "power", "remember", "find_files",
    )])
    mac = SimpleNamespace(TOOLS=[_tool("macos_volume"), _tool("macos_apps")])
    desktop = SimpleNamespace(TOOLS=[_tool("desktop_elements"), _tool("desktop_click")])
    monkeypatch.setattr(ultron_brain, "TOOLS", [_tool("get_weather")])
    monkeypatch.setattr(ultron_brain, "_modules", lambda: (pc, assistant, desktop, mac))
    monkeypatch.setattr(ultron_brain, "_tools_off", lambda: set())
    return pc, assistant, desktop, mac


def test_darwin_prunes_duplicate_schemas_but_keeps_native_and_shared_tools(monkeypatch):
    _fake_modules(monkeypatch)
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    names = {tool["function"]["name"] for tool in ultron_brain._tools()}
    assert not (ultron_brain._DARWIN_PRUNED_TOOLS & names)
    assert {"open_website", "system_status", "macos_volume", "macos_apps", "desktop_elements", "remember", "find_files"} <= names


def test_windows_tool_schemas_remain_unchanged(monkeypatch):
    _fake_modules(monkeypatch)
    monkeypatch.setattr(ultron_brain.sys, "platform", "win32")
    names = {tool["function"]["name"] for tool in ultron_brain._tools()}
    assert ultron_brain._DARWIN_PRUNED_TOOLS <= names
    assert {"open_website", "system_status", "remember", "find_files"} <= names


def test_darwin_guard_prompt_uses_native_names_only(monkeypatch):
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    monkeypatch.delenv("ULTRON_DISABLE_MACOS_TOOLS", raising=False)
    prompt = ultron_brain._guard_prompt()
    for name in ultron_brain._DARWIN_PRUNED_TOOLS:
        assert name not in prompt
    assert all(name in prompt for name in ("macos_volume", "macos_media", "macos_brightness", "macos_lock_screen", "macos_clipboard", "macos_sleep"))


def test_legacy_assistant_tools_are_safe_when_called_directly_on_darwin(monkeypatch):
    monkeypatch.setattr(assistant_tools.sys, "platform", "darwin")
    monkeypatch.setattr(assistant_tools, "_mac_osascript", lambda script: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(assistant_tools, "_clipboard", lambda: "copied text")
    monkeypatch.setattr(assistant_tools.ctypes, "windll", SimpleNamespace(), raising=False)
    monkeypatch.setattr(assistant_tools.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected subprocess")))
    monkeypatch.setattr(assistant_tools.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected process")))

    from ultron.server import macos_tools
    monkeypatch.setattr(macos_tools, "run", lambda name, args, said: "Mac brightness set.")
    monkeypatch.setattr(macos_tools, "execute", lambda action, args: "Mac action completed.")

    assert assistant_tools.run("media_control", {"action": "mute"}, "mute audio") == "Toggled mute."
    assert assistant_tools.run("set_brightness", {"level": 45}, "set brightness") == "Mac brightness set."
    lock = assistant_tools.run("lock_pc", {}, "lock")
    assert lock["confirm"] and lock["action"] == "lock_pc"
    assert assistant_tools.run("read_clipboard", {}, "read my clipboard")["untrusted"] == "the clipboard"
    power = assistant_tools.run("power", {"action": "sleep"}, "sleep")
    assert power["confirm"] and power["action"] == "power"
    assert assistant_tools.execute("lock_pc", {}) == "Mac action completed."
    assert assistant_tools.execute("power", {"action": "sleep"}) == "Mac action completed."
    assert "can't" in assistant_tools.execute("power", {"action": "restart"})
