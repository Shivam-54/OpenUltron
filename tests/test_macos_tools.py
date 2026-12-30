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
    assert macos_tools.NAMES == {
        "macos_dark_mode",
        "macos_wifi",
        "macos_battery",
        "macos_notify",
        "macos_screen_vision",
        "macos_sleep",
        "macos_send_imessage",
    }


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
