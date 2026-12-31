"""Offline tests for the Darwin desktop-control contract and Pilot dispatch."""

from __future__ import annotations

import sys
import threading
import types

from PIL import Image

from ultron.server import macos_desktop_control as mac, pilot_mode, ultron_brain


class RunningApp:
    def processIdentifier(self):
        return 72


class Ref:
    pass


def element(name="Save", role="AXButton", subrole="", x=40, y=50):
    return mac.Element(name, role, subrole, x, y, 30, 20, Ref())


def allow_access(monkeypatch, elements=()):
    app = RunningApp()
    win = Ref()
    monkeypatch.setattr(mac, "_require_accessibility", lambda: None)
    monkeypatch.setattr(mac, "_find_app", lambda _app="": app)
    monkeypatch.setattr(mac, "_window", lambda _app="": win)
    monkeypatch.setattr(mac, "_walk", lambda _win: list(elements))
    monkeypatch.setattr(mac, "_window_name", lambda _win, _app="": "Test Window")
    return app, win


def test_tool_public_contract_has_the_seven_desktop_tools():
    assert mac.NAMES == {
        "desktop_elements", "desktop_click", "desktop_point", "desktop_scroll",
        "desktop_drag", "desktop_type", "desktop_keys",
    }
    assert {tool["function"]["name"] for tool in mac.TOOLS} == mac.NAMES
    for name in ("run", "execute", "focus", "press", "click_at", "scroll", "drag", "type_text", "app_window", "switch_to_tab", "shown_name"):
        assert callable(getattr(mac, name))
    assert callable(mac.HALT) and isinstance(mac.CURSOR, dict) and isinstance(mac.GLIDE, bool)


def test_all_tool_paths_run_against_mocked_window(monkeypatch):
    controls = [element("Open", "AXButton"), element("Name", "AXTextField")]
    app, win = allow_access(monkeypatch, controls)
    monkeypatch.setattr(mac, "_press_element", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mac, "click_at", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mac, "_locate", lambda *_args, **_kwargs: (80, 90, "icon"))
    monkeypatch.setattr(mac, "scroll", lambda *_args: None)
    monkeypatch.setattr(mac, "drag", lambda *_args: None)
    monkeypatch.setattr(mac, "focus", lambda *_args: True)
    monkeypatch.setattr(mac, "execute", lambda action, args: f"executed {action}: {args.get('keys', '')}")
    monkeypatch.setattr(mac, "type_text", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mac, "_copy", lambda ref, attr, default=None: (controls[1] if attr == "AXFocusedUIElement" else ("AXTextField" if attr == "AXRole" else "")))

    listed = mac.run("desktop_elements", {"app": "Test"}, "")
    assert listed["page"]["elements"][0] == "#1 Button Open"
    assert mac.run("desktop_click", {"name": "Open", "app": "Test"}, "") == 'Clicked “Open” in Test Window.'
    assert mac.run("desktop_point", {"target": "icon", "app": "Test"}, "") == 'Clicked “icon” in Test Window.'
    assert mac.run("desktop_scroll", {"direction": "down", "steps": 2, "app": "Test"}, "") == "Scrolled down in Test Window."
    assert mac.run("desktop_drag", {"source": "Open", "target": "Name", "app": "Test"}, "") == 'Dragged “Open” onto “Name” in Test Window.'
    assert mac.run("desktop_type", {"text": "hello", "app": "Test"}, "") == "Typed into Test Window."
    assert mac.run("desktop_keys", {"keys": "cmd+t", "app": "Test"}, "") == "executed keys: cmd+t"


def test_risky_buttons_and_hotkeys_need_confirmation(monkeypatch):
    controls = [element("Delete permanently")]
    allow_access(monkeypatch, controls)
    monkeypatch.setattr(mac, "_press_element", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("clicked before confirmation")))
    draft = mac.run("desktop_click", {"name": "Delete permanently"}, "")
    assert draft["action"] == "click" and "confirm" in draft
    for shortcut in ("cmd+q", "Command+W", "cmd+shift+w", "cmd+delete", "cmd+shift+delete", "cmd+ctrl+q"):
        draft = mac.run("desktop_keys", {"keys": shortcut}, "")
        assert draft["action"] == "keys" and "confirm" in draft


def test_outbound_return_and_trash_drop_are_confirmation_gated(monkeypatch):
    controls = [element("Message", "AXTextArea"), element("Send")]
    allow_access(monkeypatch, controls)
    monkeypatch.setattr(mac, "_enter_sends", lambda _win: "the message field “Message”")
    draft = mac.run("desktop_keys", {"keys": "return"}, "")
    assert draft["action"] == "keys" and "submit" in draft["confirm"]

    monkeypatch.setattr(mac, "_find", lambda _win, label: element(label))
    draft = mac.run("desktop_drag", {"source": "report.pdf", "target": "Trash"}, "")
    assert draft["action"] == "drag" and "confirm" in draft
    assert mac.execute("drag", draft["args"]) == "Dragged “report.pdf” onto “Trash” in Test Window."


def test_secure_ax_and_secret_ocr_prompts_refuse_typing(monkeypatch, tmp_path):
    secure = element("Password", "AXSecureTextField")
    allow_access(monkeypatch, [secure])
    monkeypatch.setattr(mac, "_copy", lambda _ref, attr, default=None: None if attr == "AXFocusedUIElement" else default)
    assert "password field" in mac.run("desktop_type", {"text": "secret", "id": 1}, "").lower()

    field = element("", "AXTextArea")
    allow_access(monkeypatch, [element("Password prompt", "AXStaticText")])
    monkeypatch.setattr(mac, "_copy", lambda _ref, attr, default=None: field if attr == "AXFocusedUIElement" else ("AXTextArea" if attr == "AXRole" else ""))
    monkeypatch.setattr(mac, "_capture", lambda: (tmp_path, Image.new("RGB", (10, 10))))
    monkeypatch.setattr(mac.screen_text, "ocr", lambda _image: [[ ["Password", 1, 1, 3, 1] ]])
    monkeypatch.setattr(mac.screen_text, "asks_for_secret", lambda _lines: True)
    assert "password or verification prompt" in mac.run("desktop_type", {"text": "secret"}, "")


def test_accessibility_and_screen_recording_errors_are_actionable(monkeypatch):
    monkeypatch.setattr(mac, "_trusted", lambda: False)
    assert "Accessibility permission" in mac.run("desktop_elements", {}, "")
    monkeypatch.setattr(mac, "_trusted", lambda: True)
    monkeypatch.setattr(mac, "_window", lambda _app="": Ref())
    monkeypatch.setattr(mac, "_walk", lambda _win: [])
    monkeypatch.setattr(mac, "_locate", lambda *_a, **_k: "Screen Recording permission is missing.")
    assert "Screen Recording permission" in mac.run("desktop_point", {"target": "icon"}, "")
    monkeypatch.setattr(mac, "_quartz", lambda: types.SimpleNamespace(CGPreflightScreenCaptureAccess=lambda: False))
    try:
        mac._capture()
    except mac.ScreenCaptureUnavailable as exc:
        assert "Screen Recording permission" in str(exc)
    else:
        raise AssertionError("capture should fail when Screen Recording permission is absent")


def test_brain_enables_and_loads_darwin_backend(monkeypatch):
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    monkeypatch.delenv("ULTRON_DISABLE_DESKTOP_CONTROL", raising=False)
    assert ultron_brain.desktop_control_enabled() is True
    assert mac in ultron_brain._modules()
    monkeypatch.setenv("ULTRON_DISABLE_DESKTOP_CONTROL", "1")
    assert ultron_brain.desktop_control_enabled() is False


def test_pilot_darwin_prompt_dispatch_and_abort(monkeypatch):
    monkeypatch.setattr(pilot_mode.sys, "platform", "darwin")
    assert "Mac" in pilot_mode.prompt_for_platform() and "cmd+t" in pilot_mode.prompt_for_platform()
    assert pilot_mode._desktop_module() is mac

    fake_quartz = types.SimpleNamespace(
        CGEventCreate=lambda _source: object(),
        CGEventGetLocation=lambda _event: types.SimpleNamespace(x=12.4, y=56.8),
        kCGEventSourceStateCombinedSessionState=1,
        CGEventSourceKeyState=None,
    )
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz)
    assert pilot_mode._cursor_pos() == (12, 57)

    stop = object.__new__(pilot_mode._Stop)
    stop.why = ""
    stop.quiet_until = 0.0
    stop._done = threading.Event()
    values = iter([False, True, False, True])

    def key_state(_source, _key):
        if stop.why:
            stop._done.set()
            return False
        value = next(values)
        return value

    fake_quartz.CGEventSourceKeyState = key_state
    monkeypatch.setattr(pilot_mode.time, "sleep", lambda _seconds: None)
    stop._watch_macos()
    assert "Esc twice" in stop.why
    stop2 = object.__new__(pilot_mode._Stop)
    stop2.why = ""
    stop2.cursor = (10, 10)
    monkeypatch.setattr(pilot_mode, "_cursor_pos", lambda: (60, 10))
    assert stop2.moved() is True and "moved the mouse" in stop2.why


def test_mac_browser_shortcuts_are_platform_aware(monkeypatch):
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    monkeypatch.setattr(mac, "active_browser_app", lambda: "Safari")
    assert ultron_brain._desktop_browser_app("go back") == "Safari"
    back_pattern, back_action = next((pattern, action) for pattern, action in ultron_brain._INSTANT if pattern.search("go back") and action(pattern.search("go back")))
    assert back_action(back_pattern.search("go back"))[1] == {"keys": "cmd+[", "app": "Safari"}
    forward_pattern, forward_action = next((pattern, action) for pattern, action in ultron_brain._INSTANT if pattern.search("go forward") and action(pattern.search("go forward")))
    assert forward_action(forward_pattern.search("go forward"))[1] == {"keys": "cmd+]", "app": "Safari"}


def test_accessibility_message_names_host_app_and_pilot_surfaces_it_immediately(monkeypatch):
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    monkeypatch.delenv("ULTRON_DISABLE_DESKTOP_CONTROL", raising=False)
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    msg = mac._permission_message()
    assert "Terminal" in msg and "Accessibility" in msg and "restart Ultron" in msg

    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    assert "iTerm2" in mac._permission_message()

    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    assert "Terminal (or the app running Ultron)" in mac._permission_message()

    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    monkeypatch.setattr(mac, "_trusted", lambda: False)
    pilot_mode.STATE["on"] = False
    denied = ultron_brain._pilot(True)
    assert "Terminal" in denied and "Accessibility permission" in denied
    assert pilot_mode.STATE["on"] is False

    monkeypatch.setattr(mac, "_trusted", lambda: True)
    allowed = ultron_brain._pilot(True)
    assert "Pilot mode on" in allowed
    assert pilot_mode.STATE["on"] is True
    assert ultron_brain._pilot(False) == "Pilot mode off."
    assert pilot_mode.STATE["on"] is False
