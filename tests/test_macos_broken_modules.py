import importlib
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from ultron.server import app_tracker, browser_control, screen_text
from ultron import pilot_cursor


def test_darwin_vision_ocr_converts_to_top_left_pixels_and_helpers(monkeypatch):
    from PIL import Image
    calls, scripts = [], []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        scripts.append(Path(argv[3]).read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=0, stdout=json.dumps([[['Sign', 10, 20, 20, 16], ['In', 34, 20, 12, 16]], [['Password', 40, 50, 30, 16]]]))
    monkeypatch.setattr(screen_text.sys, "platform", "darwin")
    monkeypatch.setattr(screen_text.subprocess, "run", run)
    lines = screen_text.ocr(Image.new("RGB", (20, 10)))
    assert lines == [[['Sign', 5, 10, 10, 8], ['In', 17, 10, 6, 8]], [['Password', 20, 25, 15, 8]]]
    assert calls[0][0][0] == "/usr/bin/swift"
    assert "VNRecognizeTextRequest" in scripts[0]
    assert screen_text.find(lines, "Sign In") == [(14, 14, "Sign In")]
    assert screen_text.find(lines, "the Password button") == [(28, 29, "Password")]
    assert screen_text.asks_for_secret(lines)


def test_darwin_vision_ocr_failure_returns_none(monkeypatch):
    from PIL import Image
    monkeypatch.setattr(screen_text.sys, "platform", "darwin")
    monkeypatch.setattr(screen_text.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert screen_text.ocr(Image.new("RGB", (10, 10))) is None


def test_darwin_browser_detection_prefers_installed_bundles(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_control.sys, "platform", "darwin")
    monkeypatch.setattr(browser_control.Path, "home", lambda: tmp_path)
    apps = tmp_path / "Applications"
    binary = apps / "Google Chrome.app/Contents/MacOS/Google Chrome"
    binary.parent.mkdir(parents=True)
    binary.touch()
    monkeypatch.setattr(Path, "is_file", lambda self: self == binary)
    assert browser_control._browser_binary() == {"executable_path": str(binary)}


def test_darwin_browser_fallback_never_selects_windows_edge(monkeypatch):
    monkeypatch.setattr(browser_control.sys, "platform", "darwin")
    monkeypatch.setattr(browser_control.Path, "home", lambda: Path('/nonexistent'))
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    assert browser_control._browser_binary() == {}


def test_darwin_devtools_uses_playwright_without_win32_calls(monkeypatch):
    monkeypatch.setattr(browser_control.sys, "platform", "darwin")
    monkeypatch.setattr(browser_control, "_last_f12", 0.0)
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    from ultron.server import ultron_brain
    monkeypatch.setattr(ultron_brain, "desktop_control_enabled", lambda: True)
    monkeypatch.setattr(browser_control, "_ultron_edge_hwnd", lambda: (_ for _ in ()).throw(AssertionError("Win32 path")))
    page = SimpleNamespace(bring_to_front=lambda: None, url="about:blank")
    worker = SimpleNamespace(_ctx=None, _page=lambda devtools=False: page, _active=page, _devtools=True)
    class Handle:
        def call(self, fn, timeout=60): return fn(worker)
    monkeypatch.setattr(browser_control, "_w", lambda: Handle())
    assert browser_control.execute("browser_devtools", {}) == "Developer tools are open in the Ultron browser."
    assert browser_control._last_f12 == 100.0


def test_darwin_foreground_app_and_idle_filter(monkeypatch):
    monkeypatch.setattr(app_tracker.sys, "platform", "darwin")
    workspace = SimpleNamespace(frontmostApplication=lambda: SimpleNamespace(localizedName=lambda: "Safari"))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace)))
    q = SimpleNamespace(kCGEventSourceStateHIDSystemState=1, kCGAnyInputEventType=0, CGEventSourceSecondsSinceLastEventType=lambda *a: 10)
    monkeypatch.setitem(sys.modules, "Quartz", q)
    assert app_tracker._foreground_app() == "Safari"
    q.CGEventSourceSecondsSinceLastEventType = lambda *a: app_tracker.IDLE_LIMIT_S + 1
    assert app_tracker._foreground_app() is None


def test_darwin_tracker_start_launches_sampler(monkeypatch):
    monkeypatch.setattr(app_tracker.sys, "platform", "darwin")
    monkeypatch.setattr(app_tracker, "_started", False)
    started = []
    class Thread:
        def __init__(self, **kwargs): started.append(kwargs)
        def start(self): started.append("started")
    monkeypatch.setattr(app_tracker.threading, "Thread", Thread)
    app_tracker.start()
    assert started[0]["target"] is app_tracker._loop
    assert started[1] == "started"
    assert app_tracker._started
    monkeypatch.setattr(app_tracker, "_started", False)


def test_pilot_cursor_import_and_start_are_silent_on_darwin(monkeypatch):
    monkeypatch.setattr(pilot_cursor.sys, "platform", "darwin")
    monkeypatch.setattr(pilot_cursor, "_thread", None)
    started = []
    monkeypatch.setattr(pilot_cursor.threading, "Thread", lambda **kwargs: started.append(kwargs))
    pilot_cursor.start()
    assert started == []
    assert pilot_cursor._thread is None
