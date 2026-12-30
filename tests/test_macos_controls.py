"""Mocked checks for silent macOS system controls; no host actions are run."""

from __future__ import annotations

import subprocess

import pytest

from ultron.server import assistant_tools, pc_control


@pytest.fixture(autouse=True)
def mac_platform(monkeypatch):
    monkeypatch.setattr(assistant_tools.sys, "platform", "darwin")
    monkeypatch.setattr(pc_control, "_MAC", True)
    monkeypatch.setattr(pc_control, "_LINUX", False)
    monkeypatch.setattr(pc_control, "_running", lambda _app: None)


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=""
    )


def test_mac_set_volume_is_clamped_and_uses_osascript(monkeypatch):
    calls = []
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append((cmd, kwargs)) or completed(),
    )

    assert (
        assistant_tools.run("media_control", {"action": "set_volume", "level": 145}, "")
        == "Volume set to 100%."
    )
    assert calls[0][0] == ["osascript", "-e", "set volume output volume 100"]


@pytest.mark.parametrize(
    ("action", "current", "expected"),
    [("volume_up", "95", 100), ("volume_down", "4", 0)],
)
def test_mac_volume_steps_are_clamped(monkeypatch, action, current, expected):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return completed(current if len(calls) == 1 else "")

    monkeypatch.setattr(assistant_tools.subprocess, "run", run)
    assert (
        assistant_tools.run("media_control", {"action": action}, "")
        == f"Volume set to {expected}%."
    )
    assert calls[0] == ["osascript", "-e", "output volume of (get volume settings)"]
    assert calls[1] == ["osascript", "-e", f"set volume output volume {expected}"]


def test_mac_mute_uses_output_muted_toggle(monkeypatch):
    calls = []
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or completed(),
    )
    assert (
        assistant_tools.run("media_control", {"action": "mute"}, "") == "Toggled mute."
    )
    assert calls == [
        [
            "osascript",
            "-e",
            "set volume output muted (not (output muted of (get volume settings)))",
        ]
    ]


def test_mac_media_prefers_spotify_and_handles_no_player(monkeypatch):
    calls = []
    answers = iter([completed("Spotify\n"), completed("")])
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or next(answers),
    )
    assert (
        assistant_tools.run("media_control", {"action": "next"}, "")
        == "Sent next to Spotify."
    )
    assert 'application "Spotify" is running' in calls[0][2]
    assert 'tell application "Music" to next track' in calls[0][2]
    assert (
        assistant_tools.run("media_control", {"action": "previous"}, "")
        == "Neither Spotify nor Apple Music is running."
    )


def test_mac_clipboard_reads_pbpaste_and_handles_empty(monkeypatch):
    calls = []
    answers = iter([completed(" copied text \n"), completed("")])
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or next(answers),
    )
    assert assistant_tools._clipboard() == "copied text"
    assert assistant_tools._clipboard() == ""
    assert calls == [["pbpaste"], ["pbpaste"]]


def test_mac_open_file_uses_open_command(monkeypatch, tmp_path):
    path = tmp_path / "notes.txt"
    path.touch()
    calls = []
    monkeypatch.setattr(assistant_tools, "_LAST_FILES", [path])
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append((cmd, kwargs)) or completed(),
    )
    assert (
        assistant_tools.run("open_file", {"number": 1}, "open file 1")
        == "Opened notes.txt."
    )
    assert calls[0][0] == ["open", str(path)]


def test_mac_lock_requires_confirmation_then_uses_pmset(monkeypatch):
    calls = []
    monkeypatch.setattr(
        assistant_tools.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or completed(),
    )
    result = assistant_tools.run("lock_pc", {}, "lock my Mac")
    assert result["action"] == "lock_pc"
    assert "confirm" in result
    assert calls == []

    assert assistant_tools.execute(result["action"], result["args"]) == "Mac locked."
    assert calls == [["pmset", "displaysleepnow"]]


@pytest.mark.parametrize(
    ("spoken", "bundle"),
    [
        ("Safari", "Safari"),
        ("Spotify", "Spotify"),
        ("Claude", "Claude"),
        ("Visual Studio Code", "Visual Studio Code"),
        ("VS Code", "Visual Studio Code"),
        ("Finder", "Finder"),
        ("Terminal", "Terminal"),
    ],
)
def test_mac_open_app_resolves_common_names_via_open_a(
    monkeypatch, tmp_path, spoken, bundle
):
    monkeypatch.setattr(pc_control, "_app_dirs", lambda: [])
    calls = []
    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or completed(),
    )
    assert (
        pc_control.run("open_app", {"name": spoken}, f"open {spoken}")
        == f"Opened {bundle}."
    )
    assert calls == [["open", "-a", bundle]]


def test_mac_open_app_uses_installed_app_bundle(monkeypatch, tmp_path):
    app = tmp_path / "Local Tool.app"
    app.mkdir()
    monkeypatch.setattr(pc_control, "_app_dirs", lambda: [tmp_path])
    opened = []
    monkeypatch.setattr(pc_control, "open_path", opened.append)
    assert (
        pc_control.run("open_app", {"name": "Local Tool"}, "open local tool")
        == "Opened Local Tool."
    )
    assert opened == [str(app)]


def test_mac_close_app_keeps_confirmation_and_quits_gracefully(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        pc_control,
        "_match_processes",
        lambda _name: [SimpleNamespace(info={"name": "Spotify"})],
    )
    calls = []
    prepared = pc_control.run("close_app", {"name": "Spotify"}, "close Spotify")
    assert prepared["action"] == "close_app"
    assert "confirm" in prepared
    assert calls == []

    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd) or completed(),
    )
    assert (
        pc_control.execute(prepared["action"], prepared["args"])
        == "Asked Spotify to quit."
    )
    assert calls == [
        [
            "osascript",
            "-e",
            "on run argv\ntell application (item 1 of argv) to quit\nend run",
            "Spotify",
        ]
    ]


def test_mac_open_website_uses_default_browser_when_user_named_site(monkeypatch):
    opened = []
    monkeypatch.setattr(pc_control.webbrowser, "open", opened.append)
    assert (
        pc_control.run(
            "open_website", {"url_or_search": "example.com"}, "open example.com"
        )
        == "Opened example.com."
    )
    assert opened == ["https://example.com"]
