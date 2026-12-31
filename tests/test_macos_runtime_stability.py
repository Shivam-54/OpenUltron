from pathlib import Path
from types import SimpleNamespace

import pytest

from ultron import macos_launcher, ultron_desktop
from ultron.server import ultron_brain


_LOCAL_REQUEST = SimpleNamespace(headers={"host": "127.0.0.1:8010", "content-type": "application/json"})


def test_macos_launcher_lock_is_nonblocking_and_second_main_does_not_launch(tmp_path, monkeypatch):
    lock_path = tmp_path / "macos_launcher.lock"
    assert macos_launcher.acquire_instance_lock(lock_path)
    try:
        assert not macos_launcher.acquire_instance_lock(lock_path)
        monkeypatch.setattr(macos_launcher.sys, "platform", "darwin")
        monkeypatch.setattr(macos_launcher, "acquire_instance_lock", lambda: False)
        monkeypatch.setattr(macos_launcher, "_start", lambda *a: (_ for _ in ()).throw(AssertionError("launched child")))
        assert macos_launcher.main() == 0
    finally:
        macos_launcher.release_instance_lock()


def test_macos_launcher_flock_releases_cleanly(tmp_path):
    lock_path = tmp_path / "macos_launcher.lock"
    assert macos_launcher.acquire_instance_lock(lock_path)
    macos_launcher.release_instance_lock()
    assert macos_launcher.acquire_instance_lock(lock_path)
    macos_launcher.release_instance_lock()


def test_ultron_desktop_load_env_does_not_add_windows_espeak_path(monkeypatch, tmp_path):
    monkeypatch.setattr(ultron_desktop, "IS_WIN", False)
    monkeypatch.setattr(ultron_desktop, "KEYS", tmp_path / "missing.env")
    monkeypatch.setenv("PATH", "/usr/bin")
    ultron_desktop.load_env()
    assert r"C:\Program Files\eSpeak NG" not in __import__("os").environ["PATH"]


def test_ultron_desktop_finds_macos_chromium_bundle(monkeypatch, tmp_path):
    monkeypatch.setattr(ultron_desktop.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    app = tmp_path / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
    app.parent.mkdir(parents=True)
    app.touch()
    monkeypatch.setattr(Path, "is_file", lambda path: path == app)
    assert ultron_desktop._find_browser() == app


def test_mouth_local_uses_macos_say(monkeypatch):
    monkeypatch.setattr(ultron_desktop.sys, "platform", "darwin")
    monkeypatch.setattr(ultron_desktop.shutil, "which", lambda name: "/usr/bin/say" if name == "say" else None)
    launched = []
    class Process:
        def poll(self): return 0
    monkeypatch.setattr(ultron_desktop.subprocess, "Popen", lambda argv, **kwargs: launched.append((argv, kwargs)) or Process())
    mouth = ultron_desktop.Mouth.__new__(ultron_desktop.Mouth)
    mouth.gen = 2
    mouth._local("hello from Ultron", 2)
    assert launched[0][0] == ["/usr/bin/say", "hello from Ultron"]


def test_macos_autostart_never_writes_xdg_files(monkeypatch, tmp_path):
    monkeypatch.setattr(ultron_desktop.sys, "platform", "darwin")
    path = tmp_path / "autostart/ultron.desktop"
    monkeypatch.setattr(ultron_desktop, "AUTOSTART", path)
    ultron_desktop.set_autostart(True)
    ultron_desktop.set_autostart(False)
    assert not path.exists()
    assert ultron_desktop.autostart_on() is False


def test_presence_heartbeat_keeps_mic_health_fresh(monkeypatch):
    from ultron.server import sentinel_mode
    monkeypatch.setattr(sentinel_mode, "_presence", dict(sentinel_mode._presence))
    monkeypatch.setattr(ultron_brain, "route_state", lambda: {"direct": True, "routed": None, "local": []})
    ultron_brain.ultron_presence_set(_LOCAL_REQUEST, {"state": "hearing"})
    health = ultron_brain.dependency_health(_LOCAL_REQUEST)
    assert sentinel_mode.last_presence()["age"] < 120
    assert health["mic"] == {"status": "ok"}


def test_history_endpoint_deduplicates_overlay_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(ultron_brain, "_history_file", lambda: tmp_path / "history.jsonl")
    entries = [
        {"id": "macos-overlay-user-unique", "ts": 1000.0, "role": "user", "text": "hello", "from": "pc"},
        {"id": "macos-overlay-answer-unique", "ts": 1000.001, "role": "ultron", "text": "Hi.", "from": "pc"},
    ]
    assert ultron_brain.ultron_history_add(_LOCAL_REQUEST, {"entries": entries}) == {"added": 2}
    assert ultron_brain.ultron_history_add(_LOCAL_REQUEST, {"entries": entries}) == {"added": 0}
    got = ultron_brain.ultron_history(_LOCAL_REQUEST)
    assert [entry["id"] for entry in got["entries"]] == [entry["id"] for entry in entries]


def test_quiet_poll_filter_hides_200_polls_and_keeps_errors_and_real_requests():
    import logging

    from ultron.server.daemon import _QuietPollFilter

    filt = _QuietPollFilter()

    def make_record(method, path, status):
        return logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:50000", method, path, "1.1", status),
            None,
        )

    assert not filt.filter(make_record("GET", "/v1/ultron/presence", 200))
    assert not filt.filter(make_record("GET", "/v1/ultron/events?client=hud&listening=0", 200))
    assert not filt.filter(make_record("GET", "/health", 200))
    assert filt.filter(make_record("GET", "/v1/ultron/presence", 500))
    assert filt.filter(make_record("GET", "/v1/ultron/stats", 403))
    assert filt.filter(make_record("POST", "/v1/ultron/reply/stream", 200))
    assert filt.filter(make_record("POST", "/v1/ultron/speak", 503))


def test_chat_stream_logs_pass_and_fail(monkeypatch, caplog):
    import json
    import logging

    import httpx

    monkeypatch.setattr(
        ultron_brain,
        "_endpoint",
        lambda model: (
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            {"Authorization": "Bearer k"},
            "gemini-3.5-flash-lite",
        ),
    )

    class _FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self):
            return None

        def iter_lines(self):
            payload = json.dumps(
                {
                    "model": "gemini-3.5-flash-lite",
                    "choices": [{"delta": {"content": "Hello."}}],
                }
            )
            yield f"data: {payload}"
            yield "data: [DONE]"

    monkeypatch.setattr(ultron_brain.httpx, "stream", lambda *a, **k: _FakeStream())
    with caplog.at_level(logging.WARNING, logger="ultron.server.ultron_brain"):
        out = "".join(ultron_brain._chat_stream([{"role": "user", "content": "hey"}]))
    assert out == "Hello."
    assert any(
        "ultron brain ok model=gemini-3.5-flash-lite" in r.message and "ttft_ms=" in r.message
        for r in caplog.records
    )

    caplog.clear()

    class _FailStream:
        def __enter__(self):
            raise httpx.ReadTimeout("read timed out\nFor more information check: https://example.com")

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(ultron_brain.httpx, "stream", lambda *a, **k: _FailStream())
    monkeypatch.setattr(ultron_brain, "_local_stream", lambda msgs: (_ for _ in ()).throw(ultron_brain._NoBrain("offline")))
    with caplog.at_level(logging.WARNING, logger="ultron.server.ultron_brain"):
        try:
            list(ultron_brain._chat_stream([{"role": "user", "content": "hey"}], waits=()))
        except ultron_brain._NoBrain:
            pass
    fail_logs = [r.message for r in caplog.records if "ultron brain fail" in r.message]
    assert len(fail_logs) == 1
    assert "model=gemini-3.5-flash-lite" in fail_logs[0]
    assert "ms=" in fail_logs[0]
    assert "ReadTimeout: read timed out" in fail_logs[0]
    assert "For more information" not in fail_logs[0]


def test_install_access_log_filter_updates_existing_console_handler_without_duplicating():
    import io
    import logging

    from ultron.server.daemon import _install_access_log_filter

    logger = logging.getLogger("ultron")
    saved_handlers = list(logger.handlers)
    saved_propagate = logger.propagate
    saved_level = logger.level
    stream = io.StringIO()
    try:
        logger.handlers.clear()
        logger.setLevel(logging.WARNING)
        existing = logging.StreamHandler(stream)
        existing.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.addHandler(existing)

        _install_access_log_filter()
        _install_access_log_filter()

        assert len(logger.handlers) == 1
        logging.getLogger("ultron.server.ultron_brain").warning("ultron brain ok model=test")
        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        assert len(lines) == 1
        assert "WARNING ultron.server.ultron_brain: ultron brain ok model=test" in lines[0]
        assert lines[0][2] == ":" and lines[0][5] == ":"
    finally:
        logger.handlers[:] = saved_handlers
        logger.propagate = saved_propagate
        logger.setLevel(saved_level)


def test_self_dev_is_opt_in_for_tools_prompt_instant_and_awareness(monkeypatch):
    monkeypatch.delenv("ULTRON_SELF_DEV", raising=False)
    monkeypatch.setattr(ultron_brain.sys, "platform", "darwin")
    names = {tool["function"]["name"] for tool in ultron_brain._tools()}
    assert "self_dev" not in names
    prompt = ultron_brain._guard_prompt()
    assert "self_dev action=start" not in prompt
    assert "self_dev action=note" not in prompt
    assert ultron_brain._instant("test-self-dev", "I want this feature inside of you: tell me my battery percentage") is None
    assert ultron_brain._self_awareness() == ""

    monkeypatch.setenv("ULTRON_SELF_DEV", "yes")
    names = {tool["function"]["name"] for tool in ultron_brain._tools()}
    assert "self_dev" in names
    assert "self_dev action=start" in ultron_brain._guard_prompt()


def test_self_dev_status_endpoint_is_safe_when_disabled(monkeypatch):
    monkeypatch.delenv("ULTRON_SELF_DEV", raising=False)
    request = SimpleNamespace(headers={"host": "127.0.0.1:8010"})
    assert ultron_brain.ultron_selfdev(request) == {"state": "disabled", "enabled": False}


@pytest.mark.parametrize("enabled", ["1", "true", "yes", "on"])
def test_bug_bounty_requires_explicit_opt_in(monkeypatch, enabled):
    monkeypatch.delenv("ULTRON_ENABLE_BUGBOUNTY", raising=False)
    monkeypatch.delenv("ULTRON_DISABLE_BUGBOUNTY", raising=False)
    assert not ultron_brain._bugbounty_enabled()
    monkeypatch.setenv("ULTRON_ENABLE_BUGBOUNTY", enabled)
    assert ultron_brain._bugbounty_enabled()
    monkeypatch.setenv("ULTRON_DISABLE_BUGBOUNTY", "on")
    assert not ultron_brain._bugbounty_enabled()


def test_chat_stream_does_not_retry_custom_provider_with_empty_model(monkeypatch):
    import httpx
    import pytest

    monkeypatch.setattr(ultron_brain, "CLOUD_MODEL", "fallback-name")
    endpoints = {
        "custom-model": ("https://custom.example/v1/chat/completions", {"Authorization": "Bearer k"}, "custom-model"),
        "fallback-name": ("https://custom.example/v1/chat/completions", {"Authorization": "Bearer k"}, ""),
    }
    monkeypatch.setattr(ultron_brain, "_endpoint", lambda model: endpoints[model])
    calls = []

    class FailedStream:
        def __enter__(self):
            response = httpx.Response(429, request=httpx.Request("POST", "https://custom.example"))
            raise httpx.HTTPStatusError("limited", request=response.request, response=response)

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(ultron_brain.httpx, "stream", lambda *a, **k: calls.append((a, k)) or FailedStream())
    monkeypatch.setattr(ultron_brain, "_local_stream", lambda _m: (_ for _ in ()).throw(ultron_brain._NoBrain("offline")))
    with pytest.raises(ultron_brain._NoBrain):
        list(ultron_brain._chat_stream([{"role": "user", "content": "hi"}], model="custom-model", waits=()))
    assert len(calls) == 1
    assert calls[0][1]["json"]["model"] == "custom-model"


def test_darwin_read_screen_uses_macos_vision_after_safety_gate(monkeypatch):
    from ultron.server import assistant_tools

    monkeypatch.setattr(assistant_tools.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(
        "ultron.server.macos_tools.run",
        lambda name, args, said: calls.append((name, args, said)) or "A private screen summary.",
    )
    monkeypatch.setattr(assistant_tools, "read_screen", lambda *_: (_ for _ in ()).throw(AssertionError("Ollama path called")))
    denied = assistant_tools.run("read_screen", {"question": "Read it"}, "send it")
    assert isinstance(denied, str) and "Only look" in denied
    assert not calls
    result = assistant_tools.run("read_screen", {"question": "What is this?"}, "what is on my screen")
    assert result == {"final": "A private screen summary."}
    assert calls == [("macos_screen_vision", {"question": "What is this?"}, "what is on my screen")]


def test_darwin_start_skips_vision_warmup_by_default(monkeypatch):
    from ultron.server import assistant_tools

    monkeypatch.setattr(assistant_tools.sys, "platform", "darwin")
    for name in ("ULTRON_PRELOAD_VISION", "ULTRON_LOCAL_ONLY", "ULTRON_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    started = []

    class FakeThread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            started.append(self.target)

    monkeypatch.setattr(assistant_tools.threading, "Thread", FakeThread)
    assistant_tools.start()
    assert assistant_tools._scheduler in started
    assert assistant_tools._warm_vision not in started


def test_darwin_start_allows_explicit_vision_preload(monkeypatch):
    from ultron.server import assistant_tools

    monkeypatch.setattr(assistant_tools.sys, "platform", "darwin")
    monkeypatch.setenv("ULTRON_PRELOAD_VISION", "1")
    started = []

    class FakeThread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            started.append(self.target)

    monkeypatch.setattr(assistant_tools.threading, "Thread", FakeThread)
    assistant_tools.start()
    assert assistant_tools._warm_vision in started


def test_macos_launcher_cleanup_frontend_reaps_only_hud_port(monkeypatch):
    from ultron.cli import gui_cmd

    stopped = []
    monkeypatch.setattr(gui_cmd, "_read_frontend_state", lambda: {"pid": 4242, "port": macos_launcher.HUD_PORT})
    monkeypatch.setattr(gui_cmd, "stop_frontend", lambda *, state=None: stopped.append(state))
    macos_launcher._cleanup_frontend_if_owned()
    assert stopped == [{"pid": 4242, "port": macos_launcher.HUD_PORT}]

    stopped.clear()
    monkeypatch.setattr(gui_cmd, "_read_frontend_state", lambda: {"pid": 5173, "port": 5173})
    macos_launcher._cleanup_frontend_if_owned()
    assert stopped == []


def test_macos_launcher_stop_owned_survives_permission_error_and_timeout(monkeypatch):
    import subprocess

    signals = []

    def fake_killpg(pid, sig):
        signals.append((pid, sig))
        if sig == macos_launcher.signal.SIGKILL:
            raise PermissionError("already gone")

    class StubbornProcess:
        pid = 9999

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["vite"], timeout=timeout)

    monkeypatch.setattr(macos_launcher.os, "killpg", fake_killpg)
    macos_launcher._stop_owned(StubbornProcess())
    assert signals == [
        (9999, macos_launcher.signal.SIGTERM),
        (9999, macos_launcher.signal.SIGKILL),
    ]
