from pathlib import Path
from types import SimpleNamespace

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
            raise httpx.ReadTimeout("read timed out")

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(ultron_brain.httpx, "stream", lambda *a, **k: _FailStream())
    monkeypatch.setattr(ultron_brain, "_local_stream", lambda msgs: (_ for _ in ()).throw(ultron_brain._NoBrain("offline")))
    with caplog.at_level(logging.WARNING, logger="ultron.server.ultron_brain"):
        try:
            list(ultron_brain._chat_stream([{"role": "user", "content": "hey"}], waits=()))
        except ultron_brain._NoBrain:
            pass
    assert any(
        "ultron brain fail model=gemini-3.5-flash-lite" in r.message and "ReadTimeout" in r.message
        for r in caplog.records
    )
