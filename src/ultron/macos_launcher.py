"""Supervise the macOS API, HUD and silent status card as owned process groups."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser


API_PORT = 8010
HUD_PORT = 5180
HUD_URL = f"http://127.0.0.1:{HUD_PORT}/ultron"
STOP = threading.Event()
_INSTANCE_LOCK = None


def acquire_instance_lock(path=None) -> bool:
    """Acquire the per-user overlay lock without waiting for another launcher."""
    global _INSTANCE_LOCK
    import fcntl
    from pathlib import Path

    if _INSTANCE_LOCK is not None:
        return False
    lock_path = Path(path) if path is not None else Path.home() / ".openjarvis" / "macos_launcher.lock"
    handle = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if handle is not None:
            handle.close()
        return False
    _INSTANCE_LOCK = handle
    return True


def release_instance_lock() -> None:
    global _INSTANCE_LOCK
    if _INSTANCE_LOCK is None:
        return
    import fcntl

    try:
        fcntl.flock(_INSTANCE_LOCK.fileno(), fcntl.LOCK_UN)
    finally:
        _INSTANCE_LOCK.close()
        _INSTANCE_LOCK = None


def _request(url: str, timeout: float = 1.0) -> tuple[bool, int, bytes]:
    """Return whether a listener answered, its HTTP status, and response body."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return True, response.status, response.read(256_000)
    except urllib.error.HTTPError as exc:
        return True, exc.code, b""
    except (urllib.error.URLError, TimeoutError, OSError):
        return False, 0, b""


def _api_probe() -> tuple[bool, bool]:
    reachable, status, _ = _request(f"http://127.0.0.1:{API_PORT}/health")
    if not reachable:
        return False, False
    if status != 200:
        return True, False
    reachable, status, body = _request(f"http://127.0.0.1:{API_PORT}/v1/ultron/brain")
    if not reachable:
        return False, False
    if status != 200:
        return True, False
    try:
        return True, isinstance(json.loads(body), dict)
    except (ValueError, TypeError):
        return True, False


def _hud_probe() -> tuple[bool, bool]:
    reachable, status, body = _request(f"http://127.0.0.1:{HUD_PORT}/")
    return reachable, status == 200 and b"<title>Ultron</title>" in body


def _start(command: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(command, start_new_session=True)


def _wait_ready(
    label: str,
    probe,
    process: subprocess.Popen[bytes],
    timeout: float = 90.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not STOP.is_set():
        if process.poll() is not None:
            raise RuntimeError(f"{label} exited before becoming ready (code {process.returncode}).")
        reachable, valid = probe()
        if valid:
            return
        if reachable:
            raise RuntimeError(f"Reserved port for {label} is answering as an unexpected service.")
        time.sleep(0.4)
    if STOP.is_set():
        return
    raise RuntimeError(f"Timed out waiting for {label}.")


def _stop_owned(process: subprocess.Popen[bytes]) -> None:
    """Stop only the process group created for this exact child."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=6)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2)


def _cleanup_frontend_if_owned() -> None:
    """Reap any verified Vite child left behind if `ultron gui` exited before cleanup."""
    try:
        from ultron.cli import gui_cmd

        state = gui_cmd._read_frontend_state()
        if state.get("port") != HUD_PORT:
            return
        gui_cmd.stop_frontend(state=state)
    except Exception as exc:
        print(f"Ultron launcher: frontend cleanup warning: {exc}", file=sys.stderr)


def main() -> int:
    if sys.platform != "darwin":
        print("The macOS launcher requires macOS.", file=sys.stderr)
        return 2
    if not acquire_instance_lock():
        return 0
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda _signum, _frame: STOP.set())

    uv = os.environ.get("UV") or "uv"
    os.environ["ULTRON_API_PORT"] = str(API_PORT)
    os.environ["ULTRON_HUD_PORT"] = str(HUD_PORT)
    owned: list[subprocess.Popen[bytes]] = []
    started_frontend = False
    try:
        api_reachable, api_ok = _api_probe()
        if api_reachable and not api_ok:
            raise RuntimeError("Port 8010 is occupied by a service that is not Ultron.")
        if not api_ok:
            api = _start(
                [uv, "run", "ultron", "serve", "--host", "127.0.0.1", "--port", str(API_PORT)]
            )
            owned.append(api)
            _wait_ready("Ultron API", _api_probe, api)

        hud_reachable, hud_ok = _hud_probe()
        if hud_reachable and not hud_ok:
            raise RuntimeError("Port 5180 is occupied by a service that is not the Ultron HUD.")
        if not hud_ok:
            frontend = _start(
                [
                    uv,
                    "run",
                    "ultron",
                    "gui",
                    "--api-port",
                    str(API_PORT),
                    "--frontend-port",
                    str(HUD_PORT),
                    "--no-server",
                    "--no-browser",
                ]
            )
            started_frontend = True
            owned.append(frontend)
            _wait_ready("Ultron HUD", _hud_probe, frontend)

        if os.environ.get("ULTRON_OPEN_IN_BROWSER") == "1":
            webbrowser.open(HUD_URL)
        overlay = _start(
            [
                uv,
                "run",
                "python",
                "-m",
                "ultron.macos_overlay",
                "--api-port",
                str(API_PORT),
                "--frontend-port",
                str(HUD_PORT),
                "--open-dashboard",
            ]
        )
        owned.append(overlay)
        print("Ultron is open in its native macOS dashboard. Close this launcher or press Ctrl+C to stop services it started.")
        while not STOP.wait(0.5):
            for process in owned:
                if process.poll() is not None:
                    raise RuntimeError(f"An Ultron child exited (code {process.returncode}).")
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"Ultron launcher: {exc}", file=sys.stderr)
        return 1
    finally:
        for process in reversed(owned):
            _stop_owned(process)
        if started_frontend:
            _cleanup_frontend_if_owned()
        release_instance_lock()


if __name__ == "__main__":
    raise SystemExit(main())
