"""Mocked tests for native macOS tools; no system actions run on the host."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import httpx
import pytest

from ultron.server import macos_tools, ultron_brain


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, "")


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    monkeypatch.delenv("ULTRON_DISABLE_MACOS_TOOLS", raising=False)


def test_module_is_registered_only_on_darwin_and_respects_disable(darwin, monkeypatch):
    assert macos_tools in ultron_brain._modules()
    assert "macOS" in ultron_brain._guard_prompt()

    monkeypatch.setenv("ULTRON_DISABLE_MACOS_TOOLS", "1")
    assert macos_tools not in ultron_brain._modules()
    assert "macOS" not in ultron_brain._guard_prompt()

    monkeypatch.delenv("ULTRON_DISABLE_MACOS_TOOLS")
    monkeypatch.setattr(ultron_brain.sys, "platform", "linux")
    assert macos_tools not in ultron_brain._modules()
    assert "macOS" not in ultron_brain._guard_prompt()


def test_mac_tool_names_do_not_collide(darwin):
    names = [tool["function"]["name"] for tool in ultron_brain._all_tools()]
    assert len(names) == len(set(names))
    assert {
        "macos_dark_mode",
        "macos_wifi",
        "macos_battery",
        "macos_notify",
        "macos_screen_vision",
        "macos_sleep",
        "macos_send_imessage",
    } <= macos_tools.NAMES
    assert len(macos_tools.NAMES) == 23
    assert macos_tools in ultron_brain._modules()


@pytest.mark.parametrize(
    ("mode", "stdout", "expected"),
    [
        ("get", "true\n", "Dark Mode is on."),
        ("get", "false\n", "Dark Mode is off."),
        ("on", "", "Dark Mode enabled."),
        ("off", "", "Dark Mode disabled."),
        ("toggle", "", "Dark Mode toggled."),
    ],
)
def test_dark_mode_modes_use_osascript_argv(monkeypatch, mode, stdout, expected):
    calls = []
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or completed(stdout),
    )
    assert macos_tools.run("macos_dark_mode", {"mode": mode}, "") == expected
    assert calls[0][0][:2] == ["osascript", "-e"]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["timeout"] <= 15


def test_dark_mode_error_is_plain_text(monkeypatch):
    monkeypatch.setattr(
        macos_tools, "_osascript", lambda _script: completed(returncode=1)
    )
    assert "couldn't access" in macos_tools.run("macos_dark_mode", {"mode": "get"}, "")


def test_wifi_detects_device_and_reports_status(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1] == "-listallhardwareports":
            return completed(
                "Hardware Port: Ethernet\nDevice: en0\n\n"
                "Hardware Port: Wi-Fi\nDevice: en7\n"
            )
        return completed("Wi-Fi Power (en7): On\n")

    monkeypatch.setattr(macos_tools.subprocess, "run", run)
    assert macos_tools.run("macos_wifi", {"action": "status"}, "") == "Wi-Fi is on."
    assert calls[1][0] == ["networksetup", "-getairportpower", "en7"]
    assert all(call[1]["shell"] is False for call in calls)


def test_wifi_toggle_and_en0_fallback(monkeypatch):
    calls = []
    answers = iter([completed("no Wi-Fi hardware"), completed("")])
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or next(answers),
    )
    assert macos_tools.run("macos_wifi", {"action": "off"}, "") == "Wi-Fi off."
    assert calls[1][0] == ["networksetup", "-setairportpower", "en0", "off"]


def test_wifi_error_is_reported(monkeypatch):
    monkeypatch.setattr(
        macos_tools, "_run", lambda *_args, **_kwargs: completed(returncode=1)
    )
    assert (
        macos_tools.run("macos_wifi", {"action": "status"}, "")
        == "I couldn't access Wi-Fi settings."
    )


def test_battery_parses_pmset_and_handles_error(monkeypatch):
    monkeypatch.setattr(
        macos_tools,
        "_run",
        lambda *_args, **_kwargs: completed(
            "Now drawing from 'AC Power'\n"
            " -InternalBattery-0 (id=123)\t87%; charging; 2:40 remaining\n"
        ),
    )
    assert macos_tools.run("macos_battery", {}, "") == (
        "Battery 87%, ac power, charging, time remaining 2:40."
    )
    monkeypatch.setattr(
        macos_tools, "_run", lambda *_args, **_kwargs: completed(returncode=1)
    )
    assert (
        macos_tools.run("macos_battery", {}, "")
        == "I couldn't read the Mac battery status."
    )


def test_notification_passes_untrusted_values_as_argv(monkeypatch):
    calls = []
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or completed(),
    )
    title = 'A "quoted" title'
    message = "hello; do not run anything"
    assert (
        macos_tools.run("macos_notify", {"title": title, "message": message}, "")
        == "Notification sent."
    )
    argv = calls[0][0]
    assert argv[2].startswith("on run argv")
    assert argv[3:] == [title, message]
    assert calls[0][1]["shell"] is False


def _screen_stub(monkeypatch, temp_dir: Path):
    temp_dir.mkdir()

    def run(argv, **kwargs):
        if argv[0] == "screencapture":
            Path(argv[-1]).write_bytes(b"jpeg bytes")
        elif argv[0] == "sips":
            Path(argv[-1]).write_bytes(b"resized jpeg bytes")
        else:
            raise AssertionError(argv)
        assert kwargs["shell"] is False
        assert kwargs["timeout"] > 0
        return completed()

    monkeypatch.setattr(
        macos_tools.tempfile, "mkdtemp", lambda **_kwargs: str(temp_dir)
    )
    monkeypatch.setattr(macos_tools.subprocess, "run", run)


def test_screen_vision_posts_gemini_image_and_cleans_temp_file(monkeypatch, tmp_path):
    temp_dir = tmp_path / "screen-capture"
    _screen_stub(monkeypatch, temp_dir)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("ULTRON_MACOS_VISION_MODEL", "gemini-test-model")
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "A browser is open."}}]}

    monkeypatch.setattr(
        macos_tools.httpx,
        "post",
        lambda *args, **kwargs: calls.append((args, kwargs)) or Response(),
    )
    assert (
        macos_tools.run("macos_screen_vision", {"question": "What is open?"}, "")
        == "A browser is open."
    )
    args, kwargs = calls[0]
    assert args[0].endswith("/chat/completions")
    assert kwargs["headers"]["Authorization"] == "Bearer test-key"
    payload = kwargs["json"]
    assert payload["model"] == "gemini-test-model"
    image_url = payload["messages"][0]["content"][1]["image_url"]["url"]
    assert base64.b64decode(image_url.partition(",")[2]) == b"resized jpeg bytes"
    assert not temp_dir.exists()


def test_screen_vision_missing_key_does_not_capture(monkeypatch):
    monkeypatch.setattr(macos_tools, "_gemini_key", lambda: "")
    monkeypatch.setattr(
        macos_tools,
        "_run",
        lambda *_args, **_kwargs: pytest.fail("screen capture should not run"),
    )
    assert "GEMINI_API_KEY is missing" in macos_tools.run(
        "macos_screen_vision", {"question": "What is open?"}, ""
    )


def test_screen_vision_capture_failure_cleans_temp_file(monkeypatch, tmp_path):
    temp_dir = tmp_path / "failed-screen"
    temp_dir.mkdir()
    monkeypatch.setattr(
        macos_tools.tempfile, "mkdtemp", lambda **_kwargs: str(temp_dir)
    )
    monkeypatch.setattr(macos_tools, "_gemini_key", lambda: "test-key")
    monkeypatch.setattr(
        macos_tools, "_run", lambda *_args, **_kwargs: completed(returncode=1)
    )
    assert "Screen Recording permission" in macos_tools.run(
        "macos_screen_vision", {"question": "Read this"}, ""
    )
    assert not temp_dir.exists()


def test_screen_vision_api_failure_cleans_temp_file(monkeypatch, tmp_path):
    temp_dir = tmp_path / "api-failure"
    _screen_stub(monkeypatch, temp_dir)
    monkeypatch.setattr(macos_tools, "_gemini_key", lambda: "test-key")
    monkeypatch.setattr(
        macos_tools.httpx,
        "post",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(httpx.ConnectError("offline")),
    )
    assert (
        macos_tools.run("macos_screen_vision", {"question": "Read this"}, "")
        == "I couldn't analyze the screenshot with Gemini."
    )
    assert not temp_dir.exists()


def test_sleep_is_confirmation_gated_and_uses_pmset(monkeypatch):
    calls = []
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or completed(),
    )
    draft = macos_tools.run("macos_sleep", {}, "")
    assert draft == {
        "confirm": "Put this Mac to sleep now? Say yes to sleep, or cancel.",
        "action": "sleep",
        "args": {},
    }
    assert calls == []
    assert (
        macos_tools.execute(draft["action"], draft["args"])
        == "Putting the Mac to sleep."
    )
    assert calls[0][0] == ["pmset", "sleepnow"]
    assert calls[0][1]["shell"] is False


def test_imessage_is_confirmation_gated_and_uses_argv(monkeypatch):
    calls = []
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or completed(),
    )
    recipient = 'friend@example.com"; do shell script "bad'
    message = "Meet at 6; thanks."
    draft = macos_tools.run(
        "macos_send_imessage", {"recipient": recipient, "message": message}, ""
    )
    assert recipient in draft["confirm"] and message in draft["confirm"]
    assert draft["args"] == {"recipient": recipient, "message": message}
    assert calls == []
    assert macos_tools.execute("send_imessage", draft["args"]) == "iMessage sent."
    argv, kwargs = calls[0]
    assert argv[2].startswith("on run argv")
    assert recipient not in argv[2] and message not in argv[2]
    assert argv[3:] == [recipient, message]
    assert kwargs["shell"] is False


def test_imessage_rejects_empty_fields_without_side_effect(monkeypatch):
    monkeypatch.setattr(
        macos_tools.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("Messages must not be invoked"),
    )
    assert isinstance(
        macos_tools.run("macos_send_imessage", {"recipient": " ", "message": "hi"}, ""),
        str,
    )
    assert isinstance(
        macos_tools.run(
            "macos_send_imessage", {"recipient": "friend", "message": ""}, ""
        ),
        str,
    )


def test_notification_error_and_empty_fields(monkeypatch):
    monkeypatch.setattr(
        macos_tools, "_osascript", lambda *_args: completed(returncode=1)
    )
    assert (
        macos_tools.run("macos_notify", {"title": "Title", "message": "Body"}, "")
        == "I couldn't show the notification."
    )
    assert "both a title and a message" in macos_tools.run(
        "macos_notify", {"title": " ", "message": ""}, ""
    )


def test_sleep_error_is_reported(monkeypatch):
    monkeypatch.setattr(
        macos_tools, "_run", lambda *_args, **_kwargs: completed(returncode=1)
    )
    assert macos_tools.execute("sleep", {}) == "I couldn't put the Mac to sleep."


def test_imessage_error_is_reported(monkeypatch):
    monkeypatch.setattr(
        macos_tools, "_osascript", lambda *_args: completed(returncode=1)
    )
    assert (
        macos_tools.execute(
            "send_imessage", {"recipient": "friend@example.com", "message": "Hello"}
        )
        == "I couldn't send the iMessage."
    )


def test_screen_vision_resize_failure_cleans_temp_file(monkeypatch, tmp_path):
    temp_dir = tmp_path / "resize-failure"
    temp_dir.mkdir()
    monkeypatch.setattr(
        macos_tools.tempfile, "mkdtemp", lambda **_kwargs: str(temp_dir)
    )
    monkeypatch.setattr(macos_tools, "_gemini_key", lambda: "test-key")

    def run(argv, **_kwargs):
        if argv[0] == "screencapture":
            Path(argv[-1]).write_bytes(b"jpeg")
            return completed()
        return completed(returncode=1)

    monkeypatch.setattr(macos_tools, "_run", run)
    assert (
        macos_tools.run("macos_screen_vision", {"question": "Read this"}, "")
        == "I couldn't prepare the screenshot for Gemini."
    )
    assert not temp_dir.exists()


def test_volume_standard_additions_and_argv_safety(monkeypatch):
    calls = []
    monkeypatch.setattr(
        macos_tools, "_osascript",
        lambda script, *argv: calls.append((script, argv)) or completed("output volume: 42, output muted:false\n"),
    )
    assert macos_tools.run("macos_volume", {"action": "get"}, "") == "Output volume is 42%, unmuted."
    assert calls[-1][0] == "get volume settings" and "System Events" not in calls[-1][0]
    assert macos_tools.run("macos_volume", {"action": "set", "level": 147}, "") == "Output volume set to 100%."
    assert "set volume output volume ((item 1 of argv) as integer)" in calls[-1][0]
    assert calls[-1][1] == ("100",) and "147" not in calls[-1][0]
    macos_tools.run("macos_volume", {"action": "mute"}, "")
    assert "set volume output muted true" in calls[-1][0]
    macos_tools.run("macos_volume", {"action": "unmute"}, "")
    assert "set volume output muted false" in calls[-1][0]


def test_brightness_builtin_and_external_fallback(monkeypatch):
    import sys
    import types

    quartz = types.SimpleNamespace(
        CGMainDisplayID=lambda: 9,
        CGDisplayIsBuiltin=lambda _display: True,
        CGDisplayGetBrightness=lambda _display, _out: (0, 0.63),
        CGDisplaySetBrightness=lambda _display, _value: 0,
    )
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert macos_tools.run("macos_brightness", {"action": "get"}, "") == "Display brightness is 63%."
    assert macos_tools.run("macos_brightness", {"action": "set", "level": 35}, "") == "Display brightness set to 35%."
    quartz.CGDisplayIsBuiltin = lambda _display: False
    assert "external display" in macos_tools.run("macos_brightness", {"action": "get"}, "")


def test_bluetooth_json_is_compact_and_never_returns_raw_json(monkeypatch):
    payload = '{"SPBluetoothDataType":[{"controller_properties":{"controller_state":"attrib_BluetoothControllerStateConnected"},"devices_list":[{"device_title":"Headset","device_connected":"yes"},{"device_title":"Keyboard","device_connected":"no"}]}]}'
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or completed(payload))
    result = macos_tools.run("macos_bluetooth", {"action": "status"}, "")
    assert result == "Bluetooth is on. Connected: Headset."
    assert calls[0][0] == ["system_profiler", "SPBluetoothDataType", "-json"]
    assert "devices_list" not in result and "Keyboard" not in result
    assert "aren't supported" in macos_tools.run("macos_bluetooth", {"action": "toggle"}, "")


def test_bluetooth_summary_parses_modern_macos_device_connected_and_ignores_disconnected():
    modern = {
        "SPBluetoothDataType": [
            {
                "controller_properties": {"controller_state": "attrib_on"},
                "device_connected": [
                    {"Shivam's AirPods Pro": {"device_minorType": "Headphones"}},
                    {"Shivam's AirPods Pro": {"device_minorType": "Headphones"}},
                    {"device_title": "Magic Trackpad", "device_minorType": "Trackpad"},
                ],
                "device_not_connected": [
                    {"Old Speaker": {"device_minorType": "Speaker"}},
                    {"device_title": "Spare Keyboard", "device_connected": "yes"},
                ],
            }
        ]
    }
    result = macos_tools._bluetooth_summary(modern)
    assert result == "Bluetooth is on. Connected: Shivam's AirPods Pro, Magic Trackpad."
    assert "Old Speaker" not in result
    assert "Spare Keyboard" not in result

    legacy = {
        "SPBluetoothDataType": [
            {
                "controller_properties": {"controller_state": "attrib_on"},
                "devices_list": [
                    {"device_title": "Headset", "device_connected": "yes"},
                    {"device_title": "Mouse", "device_connected": "no"},
                ],
            }
        ]
    }
    assert macos_tools._bluetooth_summary(legacy) == "Bluetooth is on. Connected: Headset."


def test_clipboard_read_is_limited_and_write_uses_stdin(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or completed("x" * 10_500))
    assert len(macos_tools.run("macos_clipboard", {"action": "read"}, "")) == 10_000
    user_text = 'hello; "quoted" text'
    monkeypatch.setattr(macos_tools, "_run_input", lambda argv, text, **kwargs: calls.append((argv, {**kwargs, "input": text})) or completed())
    assert macos_tools.run("macos_clipboard", {"action": "write", "text": user_text}, "") == "Copied text to the clipboard."
    assert calls[-1][0] == ["pbcopy"] and calls[-1][1]["input"] == user_text


def test_spotlight_argv_scope_and_cap(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or completed("/a\n/b\n/c\n/d\n"))
    assert macos_tools.run("macos_spotlight", {"query": 'name == "x"; touch bad', "directory": str(tmp_path), "limit": 3}, "") == "/a\n/b\n/c"
    assert calls[0][0] == ["mdfind", "-onlyin", str(tmp_path), 'name == "x"; touch bad']
    assert macos_tools.run("macos_spotlight", {"query": "x", "limit": 500}, "").count("\n") == 3


@pytest.mark.parametrize(
    ("tool", "args", "action"),
    [
        ("macos_lock_screen", {}, "lock_screen"),
        ("macos_apps", {"action": "quit", "name": "A \"quoted\" app"}, "quit_app"),
        ("macos_calendar", {"action": "create", "title": "Review", "start": "June 1, 2026 10:00 AM", "end": "June 1, 2026 11:00 AM"}, "create_calendar_event"),
        ("macos_mail", {"action": "send", "to": "x@example.com", "subject": "Hello", "body": "Hi"}, "send_mail"),
        ("macos_browser", {"action": "close", "browser": "Safari", "index": 2}, "close_browser_tab"),
        ("macos_finder", {"action": "trash", "path": "/tmp/a; do not run"}, "trash_file"),
        ("macos_shortcuts", {"action": "run", "name": "Pay; now"}, "run_shortcut"),
    ],
)
def test_all_seven_new_risky_actions_are_confirmation_gated(monkeypatch, tool, args, action):
    monkeypatch.setattr(macos_tools, "_browser_choice", lambda _browser="": "Safari")
    monkeypatch.setattr(macos_tools, "_run", lambda *_args, **_kwargs: pytest.fail("no action before confirmation"))
    monkeypatch.setattr(macos_tools, "_osascript", lambda *_args, **_kwargs: pytest.fail("no AppleScript before confirmation"))
    draft = macos_tools.run(tool, args, "")
    assert isinstance(draft, dict) and draft["action"] == action


def test_apps_list_launch_and_quit_argv_safety(monkeypatch):
    class App:
        def __init__(self, name): self.name = name
        def activationPolicy(self): return 0
        def isTerminated(self): return False
        def localizedName(self): return self.name
    workspace = type("Workspace", (), {"runningApplications": lambda _self: [App("Finder"), App("Terminal")], "frontmostApplication": lambda _self: None})()
    monkeypatch.setitem(__import__("sys").modules, "AppKit", type("AppKitStub", (), {"NSWorkspace": type("NSWorkspaceStub", (), {"sharedWorkspace": staticmethod(lambda: workspace)})}))
    assert macos_tools.run("macos_apps", {"action": "list"}, "") == "Running GUI apps: Finder, Terminal"
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or completed())
    name = 'Visual Studio Code; do shell script "bad"'
    assert macos_tools.run("macos_apps", {"action": "launch", "name": name}, "") == f"Opened or focused {name}."
    assert calls[0][0] == ["open", "-a", name]
    scripts = []
    monkeypatch.setattr(macos_tools, "_osascript", lambda script, *argv: scripts.append((script, argv)) or completed())
    draft = macos_tools.run("macos_apps", {"action": "quit", "name": name}, "")
    assert draft["action"] == "quit_app"
    assert macos_tools.execute(draft["action"], draft["args"]) == f"Quit {name}."
    assert name not in scripts[0][0] and scripts[0][1] == (name,)


def test_notes_reminders_and_contacts_use_argv_and_valid_append(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_tools, "_osascript", lambda script, *argv: calls.append((script, argv)) or completed("ok"))
    title = 'x"; do shell script "bad'
    body = "add this"
    assert macos_tools.run("macos_notes", {"action": "search", "query": title}, "") == "ok"
    assert title not in calls[-1][0] and calls[-1][1] == (title,)
    assert macos_tools.run("macos_notes", {"action": "append", "title": title, "body": body}, "") == "ok"
    assert "set body of targetNote to (body of targetNote) & (item 2 of argv)" in calls[-1][0]
    assert "append " not in calls[-1][0] and calls[-1][1] == (title, body)
    assert macos_tools.run("macos_reminders", {"action": "add", "list": title, "title": body}, "") == "ok"
    assert title not in calls[-1][0] and calls[-1][1] == (title, body)
    assert macos_tools.run("macos_reminders", {"action": "complete", "title": "Buy milk"}, "") == "ok"
    assert "set completed of targetReminder to true" in calls[-1][0] and calls[-1][1] == ("Buy milk",)
    assert macos_tools.run("macos_contacts", {"name": title}, "") == "ok"
    contact_script, contact_args = calls[-1]
    assert title not in contact_script and contact_args == (title,)
    assert "if (count of phoneItems) > 0" in contact_script
    assert "if (count of emailItems) > 0" in contact_script


def test_calendar_mail_and_browser_execute_scripts_are_argv_safe(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_tools, "_osascript", lambda script, *argv: calls.append((script, argv)) or completed("done"))
    assert macos_tools.run("macos_calendar", {"action": "list", "days": 4}, "") == "done"
    assert calls[-1][1] == ("4",)
    event = {"action": "create", "title": 'Demo"; bad', "start": "June 1, 2026 10:00 AM", "end": "June 1, 2026 11:00 AM"}
    draft = macos_tools.run("macos_calendar", event, "")
    assert draft["action"] == "create_calendar_event"
    macos_tools.execute(draft["action"], draft["args"])
    script, argv = calls[-1]
    assert event["title"] not in script and argv[0] == event["title"]
    mail = macos_tools.run("macos_mail", {"action": "send", "to": 'a";bad', "subject": "subject", "body": "body"}, "")
    assert mail["action"] == "send_mail"
    macos_tools.execute(mail["action"], mail["args"])
    assert calls[-1][1] == ('a";bad', "subject", "body")
    assert 'a";bad' not in calls[-1][0]

    monkeypatch.setattr(macos_tools, "_browser_choice", lambda _browser="": "Safari")
    assert macos_tools.run("macos_browser", {"action": "switch", "index": 3}, "") == "done"
    assert "tab ((item 2 of argv) as integer)" in calls[-1][0] and calls[-1][1] == ("switch", "3")
    assert macos_tools.run("macos_browser", {"action": "active"}, "") == "done"
    assert "current tab" in calls[-1][0] and "name" in calls[-1][0] and "URL" in calls[-1][0]
    monkeypatch.setattr(macos_tools, "_browser_choice", lambda _browser="": "Google Chrome")
    assert macos_tools.run("macos_browser", {"action": "switch", "index": 4}, "") == "done"
    assert "active tab index" in calls[-1][0] and "as integer" in calls[-1][0] and "item 2 of argv" in calls[-1][0]
    assert calls[-1][1] == ("switch", "4")
    assert macos_tools.run("macos_browser", {"action": "active"}, "") == "done"
    assert "active tab" in calls[-1][0] and "title" in calls[-1][0] and "URL" in calls[-1][0]


def test_media_finder_shortcuts_and_app_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(macos_tools, "_player_running", lambda name: name == "Spotify" or name == "Music")
    monkeypatch.setattr(macos_tools, "_player_state", lambda _name: "playing")
    scripts = []
    monkeypatch.setattr(macos_tools, "_osascript", lambda script, *argv: scripts.append((script, argv)) or completed("Track — Artist (playing)"))
    assert macos_tools.run("macos_media", {"action": "now_playing"}, "") == "Track — Artist (playing)"
    assert 'tell application "Spotify"' in scripts[-1][0]
    monkeypatch.setattr(macos_tools, "_player_state", lambda _name: "paused")
    macos_tools.run("macos_media", {"action": "play"}, "")
    assert 'tell application "Music"' in scripts[-1][0]
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or completed("Personal\n"))
    assert macos_tools.run("macos_shortcuts", {"action": "list"}, "") == "Personal"
    shortcut = 'x"; do shell script "bad'
    draft = macos_tools.run("macos_shortcuts", {"action": "run", "name": shortcut}, "")
    assert draft["action"] == "run_shortcut"
    macos_tools.execute(draft["action"], draft["args"])
    assert calls[-1][0] == ["shortcuts", "run", shortcut]
    assert macos_tools.run("macos_finder", {"action": "open", "path": str(tmp_path)}, "").startswith("Opened")
    assert calls[-1][0] == ["open", str(tmp_path)]
    draft = macos_tools.run("macos_finder", {"action": "trash", "path": str(tmp_path / "x")}, "")
    macos_tools.execute(draft["action"], draft["args"])
    assert str(tmp_path / "x") not in scripts[-1][0] and scripts[-1][1] == (str(tmp_path / "x"),)


def test_all_seven_confirmation_execute_routes_are_implemented(monkeypatch):
    calls = []
    monkeypatch.setattr(macos_tools, "_run", lambda argv, **kwargs: calls.append(("run", argv, kwargs)) or completed())
    monkeypatch.setattr(macos_tools, "_osascript", lambda script, *argv: calls.append(("script", script, argv)) or completed())
    monkeypatch.setattr(macos_tools, "_browser_script", lambda _browser, action: f"close integer {action}")
    actions = [
        ("lock_screen", {}),
        ("quit_app", {"name": "Notes"}),
        ("create_calendar_event", {"title": "Meeting", "start": "June 1 2026 10:00 AM", "end": "June 1 2026 11:00 AM", "calendar": "Work", "notes": "agenda"}),
        ("send_mail", {"to": "a@example.com", "subject": "Hello", "body": "Text"}),
        ("close_browser_tab", {"browser": "Safari", "index": 2}),
        ("trash_file", {"path": "/tmp/item"}),
        ("run_shortcut", {"name": "My Shortcut"}),
    ]
    for action, args in actions:
        assert isinstance(macos_tools.execute(action, args), str)
    assert len(calls) == 7
    assert calls[0][0] == "run" and calls[0][1][1] == "-suspend"
    assert calls[2][2][0] == "Meeting" and calls[3][2] == ("a@example.com", "Hello", "Text")
    assert calls[4][2] == ("close", "2") and calls[5][2] == ("/tmp/item",)
    assert calls[6][1] == ["shortcuts", "run", "My Shortcut"]


def test_new_tools_return_plain_errors_when_native_services_fail(monkeypatch):
    def offline(*_args, **_kwargs):
        raise OSError("service unavailable")

    monkeypatch.setattr(macos_tools, "_osascript", offline)
    assert "couldn't read output volume" in macos_tools.run("macos_volume", {"action": "get"}, "")
    assert "couldn't access Apple Notes" in macos_tools.run("macos_notes", {"action": "list"}, "")
    assert "couldn't access Apple Reminders" in macos_tools.run("macos_reminders", {"action": "list"}, "")
    assert "couldn't read Calendar" in macos_tools.run("macos_calendar", {"action": "list"}, "")
    assert "couldn't read Apple Mail" in macos_tools.run("macos_mail", {"action": "unread"}, "")
    monkeypatch.setattr(macos_tools, "_browser_choice", lambda _browser="": "Safari")
    assert "couldn't control Safari" in macos_tools.run("macos_browser", {"action": "active"}, "")
    monkeypatch.setattr(macos_tools, "_player_running", lambda _name: True)
    assert "couldn't control" in macos_tools.run("macos_media", {"action": "pause"}, "")
    assert "couldn't move" in macos_tools.execute("trash_file", {"path": "/tmp/a"})
    monkeypatch.setattr(macos_tools, "_run", offline)
    assert "couldn't search" in macos_tools.run("macos_spotlight", {"query": "x"}, "")
    assert "couldn't read Bluetooth" in macos_tools.run("macos_bluetooth", {"action": "status"}, "")


def test_confirmation_dictionary_routes_through_brain_to_macos_execute(monkeypatch):
    from ultron import owner_lock

    monkeypatch.setattr(owner_lock, "allowed", lambda _name: True)
    monkeypatch.setattr(ultron_brain, "_modules", lambda: (macos_tools,))
    ultron_brain._DRAFTS.clear()
    result = ultron_brain._run_tool_raw("stage4b-test", "macos_lock_screen", {}, "")
    assert result == "Prepared but NOT done yet; the user must confirm."
    draft = ultron_brain._DRAFTS["stage4b-test"]
    assert draft["mod"] == macos_tools.__name__ and draft["action"] == "lock_screen"
    monkeypatch.setattr(macos_tools, "execute", lambda action, args: f"approved {action}")
    assert ultron_brain._approved("stage4b-test", draft, "yes") == "approved lock_screen"
    ultron_brain._DRAFTS.pop("stage4b-test", None)
