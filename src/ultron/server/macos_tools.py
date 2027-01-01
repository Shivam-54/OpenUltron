"""Native macOS tools for silent system controls and screen vision.

The module is loaded by ultron_brain only on Darwin. Risky actions return
the normal confirmation dictionary and run only through execute().
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                **({"required": required} if required else {}),
            },
        },
    }


_STRING = {"type": "string"}
TOOLS = [
    _tool(
        "macos_dark_mode",
        "Read, enable, disable or toggle macOS Dark Mode.",
        {"mode": {"type": "string", "enum": ["get", "on", "off", "toggle"]}},
        ["mode"],
    ),
    _tool(
        "macos_wifi",
        "Read Wi-Fi power status or turn Wi-Fi on or off.",
        {"action": {"type": "string", "enum": ["status", "on", "off"]}},
        ["action"],
    ),
    _tool(
        "macos_battery",
        "Read Mac battery, power source, charge state and time estimate.",
    ),
    _tool(
        "macos_notify",
        "Show a native macOS notification.",
        {"title": _STRING, "message": _STRING},
        ["title", "message"],
    ),
    _tool(
        "macos_screen_vision",
        "Capture the Mac screen and ask Gemini a question about it.",
        {"question": _STRING},
        ["question"],
    ),
    _tool("macos_sleep", "Put this Mac to sleep (requires your confirmation)."),
    _tool(
        "macos_send_imessage",
        "Send an iMessage (requires your confirmation).",
        {"recipient": _STRING, "message": _STRING},
        ["recipient", "message"],
    ),
    _tool("macos_volume", "Read or set speaker output volume and mute state.", {"action": {"type": "string", "enum": ["get", "set", "mute", "unmute"]}, "level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["action"]),
    _tool("macos_brightness", "Read or set built-in display brightness.", {"action": {"type": "string", "enum": ["get", "set"]}, "level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["action"]),
    _tool("macos_bluetooth", "Read Bluetooth power and connected-device status. Power changes may be unsupported.", {"action": {"type": "string", "enum": ["status", "on", "off", "toggle"]}}),
    _tool("macos_clipboard", "Read or write plain text in the Mac clipboard.", {"action": {"type": "string", "enum": ["read", "write"]}, "text": _STRING}, ["action"]),
    _tool("macos_spotlight", "Search indexed local files with Spotlight.", {"query": _STRING, "directory": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["query"]),
    _tool("macos_lock_screen", "Lock the Mac screen (requires confirmation)."),
    _tool("macos_apps", "List running GUI apps, launch/focus or hide an app, or quit it with confirmation.", {"action": {"type": "string", "enum": ["list", "launch", "focus", "hide", "quit"]}, "name": _STRING}, ["action"]),
    _tool("macos_notes", "List, search, read, create or append to Apple Notes.", {"action": {"type": "string", "enum": ["list", "search", "read", "create", "append"]}, "query": _STRING, "title": _STRING, "body": _STRING}),
    _tool("macos_reminders", "List open Apple Reminders, add a reminder or complete one.", {"action": {"type": "string", "enum": ["list", "add", "complete"]}, "list": _STRING, "title": _STRING}),
    _tool("macos_calendar", "List upcoming Calendar events or prepare an event for confirmation.", {"action": {"type": "string", "enum": ["list", "create"]}, "days": {"type": "integer", "minimum": 1, "maximum": 365}, "title": _STRING, "start": _STRING, "end": _STRING, "calendar": _STRING, "notes": _STRING}),
    _tool("macos_mail", "List unread Apple Mail subjects or prepare an email for confirmation.", {"action": {"type": "string", "enum": ["unread", "send"]}, "to": _STRING, "subject": _STRING, "body": _STRING}),
    _tool("macos_browser", "Inspect Safari or Chrome tabs, open a URL, switch tabs, or prepare a tab close for confirmation.", {"action": {"type": "string", "enum": ["active", "list", "open", "switch", "close"]}, "browser": _STRING, "url": _STRING, "index": {"type": "integer", "minimum": 1}}),
    _tool("macos_media", "Control Spotify or Apple Music without launching a player.", {"action": {"type": "string", "enum": ["now_playing", "play", "pause", "toggle", "next", "previous"]}, "player": _STRING}),
    _tool("macos_finder", "Open a folder, reveal a file or prepare moving a file to Trash for confirmation.", {"action": {"type": "string", "enum": ["open", "reveal", "trash"]}, "path": _STRING}, ["action", "path"]),
    _tool("macos_shortcuts", "List Apple Shortcuts or prepare a named Shortcut to run for confirmation.", {"action": {"type": "string", "enum": ["list", "run"]}, "name": _STRING}),
    _tool("macos_contacts", "Search Apple Contacts by name and return available phone numbers and email addresses.", {"name": _STRING}, ["name"]),
]
NAMES = {item["function"]["name"] for item in TOOLS}


def _run(argv: list[str], timeout: float = 15) -> subprocess.CompletedProcess[str]:
    """Run a fixed executable with argv only; no shell interpretation."""
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        shell=False,
    )


def _osascript(script: str, *argv: str) -> subprocess.CompletedProcess[str]:
    return _run(["osascript", "-e", script, *argv], timeout=15)


def _run_input(argv: list[str], text: str, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, input=text, capture_output=True, text=True, timeout=timeout,
        check=False, shell=False,
    )


def _volume(action: str, level: Any = None) -> str:
    if action == "get":
        try:
            result = _osascript("get volume settings")
        except (OSError, subprocess.SubprocessError):
            return "I couldn't read output volume settings."
        if result.returncode:
            return "I couldn't read output volume settings."
        output = re.search(r"output volume\s*:\s*(\d+)", result.stdout, re.I)
        muted = re.search(r"output muted\s*:\s*(true|false)", result.stdout, re.I)
        if not output:
            return "Output volume status is unavailable."
        state = "muted" if muted and muted.group(1).lower() == "true" else "unmuted"
        return f"Output volume is {output.group(1)}%, {state}."
    if action == "set":
        try:
            value = max(0, min(100, int(level)))
        except (TypeError, ValueError):
            return "Choose a volume from 0 to 100."
        script = "on run argv\n set volume output volume ((item 1 of argv) as integer)\nend run"
        try:
            result = _osascript(script, str(value))
        except (OSError, subprocess.SubprocessError):
            return "I couldn't set output volume."
        return f"Output volume set to {value}%." if result.returncode == 0 else "I couldn't set output volume."
    if action in {"mute", "unmute"}:
        muted = "true" if action == "mute" else "false"
        try:
            result = _osascript(f"set volume output muted {muted}")
        except (OSError, subprocess.SubprocessError):
            return "I couldn't change output mute."
        return f"Output {action}d." if result.returncode == 0 else "I couldn't change output mute."
    return "Choose volume get, set, mute or unmute."


def _brightness(action: str, level: Any = None) -> str:
    try:
        import Quartz

        display = Quartz.CGMainDisplayID()
        if not Quartz.CGDisplayIsBuiltin(display):
            return "Built-in display brightness is unsupported on the current external display."
        if action == "get":
            value = Quartz.CGDisplayGetBrightness(display, None)
            if isinstance(value, tuple):
                status, brightness = value[0], value[-1]
                if status not in (0, True):
                    return "Built-in display brightness is unavailable."
                value = brightness
            return f"Display brightness is {round(float(value) * 100)}%."
        if action == "set":
            value = max(0, min(100, int(level))) / 100
            result = Quartz.CGDisplaySetBrightness(display, value)
            return f"Display brightness set to {round(value * 100)}%." if result in (0, None) else "I couldn't set built-in display brightness."
    except (ImportError, AttributeError, OSError, TypeError, ValueError):
        return "Built-in display brightness control is unavailable on this Mac."
    return "Choose brightness get or set."


def _bluetooth_summary(data: dict[str, Any]) -> str:
    roots = data.get("SPBluetoothDataType") or []
    state = "unknown"
    devices: list[str] = []

    def walk(value: Any) -> None:
        nonlocal state
        if isinstance(value, dict):
            for key, item in value.items():
                lowered = str(key).lower()
                if lowered == "device_not_connected":
                    continue
                if lowered in {"controller_state", "controller_power", "power_state", "bluetooth_power"}:
                    text = str(item).lower()
                    if any(token in text for token in ("on", "powered", "connected")) and not any(token in text for token in ("off", "disconnected")):
                        state = "on"
                    elif "off" in text or "disabled" in text or text in {"no", "false"}:
                        state = "off"
                if lowered == "device_connected" and isinstance(item, list):
                    for device in item:
                        if not isinstance(device, dict):
                            continue
                        explicit = str(device.get("device_title") or device.get("name") or device.get("device_name") or "").strip()
                        if explicit:
                            devices.append(explicit)
                            continue
                        for dev_name, dev_meta in device.items():
                            label = str(dev_name).strip()
                            if label and isinstance(dev_meta, dict):
                                devices.append(label)
                    continue
                if lowered in {"devices_list", "devices"} and isinstance(item, list):
                    for device in item:
                        if not isinstance(device, dict):
                            continue
                        label = str(device.get("device_title") or device.get("name") or device.get("device_name") or "").strip()
                        connected = str(device.get("device_connected", device.get("connected", ""))).lower()
                        if label and (connected in {"yes", "true", "1", "connected"} or "connected" in connected):
                            devices.append(label)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(roots)
    unique = list(dict.fromkeys(devices))
    summary = f"Bluetooth is {state}."
    if unique:
        summary += " Connected: " + ", ".join(unique[:12]) + "."
    else:
        summary += " No connected devices reported."
    return summary


def _bluetooth(action: str) -> str:
    if action in {"on", "off", "toggle"}:
        return "Bluetooth power changes aren't supported by the built-in macOS tool; use System Settings."
    if action not in {"status", ""}:
        return "Choose Bluetooth status."
    try:
        result = _run(["system_profiler", "SPBluetoothDataType", "-json"], timeout=20)
        if result.returncode:
            return "I couldn't read Bluetooth status."
        data = __import__("json").loads(result.stdout)
        return _bluetooth_summary(data)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "I couldn't read Bluetooth status."


def _clipboard(action: str, text: str = "") -> str:
    if action == "read":
        try:
            result = _run(["pbpaste"], timeout=10)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't read the clipboard."
        if result.returncode:
            return "I couldn't read the clipboard."
        value = result.stdout[:10_000]
        return value if value else "The clipboard is empty."
    if action == "write":
        try:
            result = _run_input(["pbcopy"], str(text)[:100_000], timeout=10)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't write the clipboard."
        return "Copied text to the clipboard." if result.returncode == 0 else "I couldn't write the clipboard."
    return "Choose clipboard read or write."


def _spotlight(query: str, directory: str = "", limit: Any = 15) -> str:
    query = query.strip()
    if not query:
        return "Tell me what to find with Spotlight."
    try:
        cap = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        cap = 15
    argv = ["mdfind"]
    if directory.strip():
        folder = Path(directory).expanduser()
        if not folder.is_dir():
            return "That Spotlight search folder doesn't exist or isn't a directory."
        argv.extend(["-onlyin", str(folder)])
    argv.append(query)
    try:
        result = _run(argv, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't search with Spotlight."
    if result.returncode:
        return "I couldn't search with Spotlight."
    paths = [line.strip() for line in result.stdout.splitlines() if line.strip()][:cap]
    return "\n".join(paths) if paths else "Spotlight found no matching files."


def _running_gui_apps() -> list[Any]:
    from AppKit import NSWorkspace
    return [app for app in (NSWorkspace.sharedWorkspace().runningApplications() or []) if app.activationPolicy() == 0 and not app.isTerminated()]


def _app_display(app: Any) -> str:
    try:
        return str(app.localizedName() or "")
    except Exception:
        return ""


def _app_exists(name: str) -> bool:
    want = name.casefold()
    return any(_app_display(app).casefold() == want for app in _running_gui_apps())


def _apps(action: str, name: str = "") -> Any:
    if action == "list":
        try:
            names = sorted({_app_display(app) for app in _running_gui_apps() if _app_display(app)})
        except Exception:
            return "I couldn't list running Mac apps."
        return "Running GUI apps: " + ", ".join(names) if names else "No running GUI apps found."
    name = name.strip()
    if not name:
        return "Name an app for this action."
    if action in {"launch", "focus"}:
        try:
            result = _run(["open", "-a", name], timeout=20)
        except (OSError, subprocess.SubprocessError):
            return f"I couldn't open {name}."
        return f"Opened or focused {name}." if result.returncode == 0 else f"I couldn't open {name}."
    if action == "hide":
        script = "on run argv\n tell application (item 1 of argv) to set visible to false\nend run"
        try:
            result = _osascript(script, name)
        except (OSError, subprocess.SubprocessError):
            return f"I couldn't hide {name}."
        return f"Hid {name}." if result.returncode == 0 else f"I couldn't hide {name}."
    if action == "quit":
        return {"confirm": f"Quit {name}? Say yes to quit it, or cancel.", "action": "quit_app", "args": {"name": name}}
    return "Choose apps list, launch, focus, hide or quit."


def _notes(action: str, query: str = "", title: str = "", body: str = "") -> str:
    if action == "list":
        script = """tell application "Notes"
 set out to {}
 repeat with n in (every note)
  set end of out to name of n
  if (count of out) is 15 then exit repeat
 end repeat
 set AppleScript's text item delimiters to linefeed
 return out as text
end tell"""
        argv: tuple[str, ...] = ()
    elif action == "search":
        if not query.strip(): return 'Give me a Notes search "query".'
        script = """on run argv
 tell application "Notes"
  set out to {}
  repeat with n in (every note whose name contains (item 1 of argv))
   set end of out to name of n
   if (count of out) is 25 then exit repeat
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
 end tell
end run"""
        argv = (query,)
    elif action == "read":
        if not title.strip(): return "Name the note to read."
        script = """on run argv
 tell application "Notes"
  set targetNote to first note whose name is (item 1 of argv)
  return body of targetNote
 end tell
end run"""
        argv = (title,)
    elif action == "create":
        if not title.strip(): return "Give the new note a title."
        script = """on run argv
 tell application "Notes"
  make new note at folder "Notes" with properties {name:(item 1 of argv), body:(item 2 of argv)}
 end tell
 return "Note created."
end run"""
        argv = (title, body)
    elif action == "append":
        if not title.strip(): return "Name the note to update."
        script = """on run argv
 tell application "Notes"
  set targetNote to first note whose name is (item 1 of argv)
  set body of targetNote to (body of targetNote) & (item 2 of argv)
 end tell
 return "Note updated."
end run"""
        argv = (title, body)
    else:
        return "Choose Notes list, search, read, create or append."
    try:
        result = _osascript(script, *argv)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't access Apple Notes."
    return result.stdout.strip() or ("No matching notes." if action in {"list", "search"} else "Done.") if result.returncode == 0 else "I couldn't access Apple Notes."


def _reminders(action: str, list_name: str = "", title: str = "") -> str:
    if action == "list":
        script = """on run argv
 tell application "Reminders"
  set out to {}
  if (count of argv) is greater than 0 and (item 1 of argv) is not "" then
   set reminderItems to (every reminder of list (item 1 of argv) whose completed is false)
  else
   set reminderItems to (every reminder whose completed is false)
  end if
  repeat with r in reminderItems
   set end of out to name of r
   if (count of out) is 30 then exit repeat
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
 end tell
end run"""
        argv = (list_name,)
    elif action == "add":
        if not title.strip(): return "Give the reminder a title."
        script = """on run argv
 tell application "Reminders"
  if (count of argv) > 1 and (item 1 of argv) is not "" then
   make new reminder at end of reminders of list (item 1 of argv) with properties {name:(item 2 of argv)}
  else
   make new reminder with properties {name:(item 2 of argv)}
  end if
 end tell
 return "Reminder added."
end run"""
        argv = (list_name, title)
    elif action == "complete":
        if not title.strip(): return "Name the reminder to complete."
        script = """on run argv
 tell application "Reminders"
  set targetReminder to first reminder whose name is (item 1 of argv) and completed is false
  set completed of targetReminder to true
 end tell
 return "Reminder completed."
end run"""
        argv = (title,)
    else:
        return "Choose Reminders list, add or complete."
    try:
        result = _osascript(script, *argv)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't access Apple Reminders."
    return result.stdout.strip() or ("No open reminders." if action == "list" else "Done.") if result.returncode == 0 else "I couldn't access Apple Reminders."


def _calendar_list(days: Any = 7) -> str:
    try:
        count = max(1, min(365, int(days)))
    except (TypeError, ValueError):
        count = 7
    script = """on run argv
 set startDate to current date
 set endDate to startDate + ((item 1 of argv) as integer) * days
 tell application "Calendar"
  set out to {}
  repeat with c in calendars
   repeat with e in (every event of c whose start date is greater than or equal to startDate and start date is less than or equal to endDate)
    set end of out to ((start date of e) as text) & " — " & summary of e
    if (count of out) is 25 then exit repeat
   end repeat
   if (count of out) is 25 then exit repeat
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
 end tell
end run"""
    try:
        result = _osascript(script, str(count))
    except (OSError, subprocess.SubprocessError):
        return "I couldn't read Calendar events."
    return result.stdout.strip() or "No upcoming events." if result.returncode == 0 else "I couldn't read Calendar events."


def _calendar_create(args: dict[str, Any]) -> dict[str, Any] | str:
    title, start, end = (str(args.get(k, "")).strip() for k in ("title", "start", "end"))
    if not title or not start or not end:
        return "A Calendar event needs a title, start time and end time."
    payload = {"title": title, "start": start, "end": end, "calendar": str(args.get("calendar", "Calendar")), "notes": str(args.get("notes", ""))}
    return {"confirm": f"Create Calendar event “{title}” from {start} to {end}? Say yes to create it, or cancel.", "action": "create_calendar_event", "args": payload}


def _mail_unread() -> str:
    script = """tell application "Mail"
 set out to {}
 repeat with m in (messages of inbox whose read status is false)
  set end of out to (subject of m) & " — " & (sender of m)
  if (count of out) is 20 then exit repeat
 end repeat
 set AppleScript's text item delimiters to linefeed
 return out as text
end tell"""
    try:
        result = _osascript(script)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't read Apple Mail."
    return result.stdout.strip() or "No unread inbox messages." if result.returncode == 0 else "I couldn't read Apple Mail."


def _mail_send(args: dict[str, Any]) -> dict[str, Any] | str:
    to, subject, body = (str(args.get(k, "")).strip() for k in ("to", "subject", "body"))
    if not to or not subject:
        return "An email needs a recipient and subject."
    return {"confirm": f"Send email to {to} with subject “{subject}”? Say yes to send it, or cancel.", "action": "send_mail", "args": {"to": to, "subject": subject, "body": body}}


def _browser_choice(requested: str = "") -> str:
    requested = requested.strip().casefold()
    if requested in {"safari", "chrome", "google chrome"}:
        return "Google Chrome" if requested in {"chrome", "google chrome"} else "Safari"
    try:
        from AppKit import NSWorkspace
        apps = list(NSWorkspace.sharedWorkspace().runningApplications() or [])
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        def label(app: Any) -> str:
            return str(app.localizedName() or "")
        candidates = ([front] if front is not None else []) + [a for a in apps if a is not front]
        for app in candidates:
            name = label(app).casefold()
            if name in {"safari", "google chrome"}:
                return "Google Chrome" if name == "google chrome" else "Safari"
    except Exception:
        pass
    return ""


def _browser_script(browser: str, action: str) -> str:
    if browser == "Safari":
        return {
            "active": 'tell application "Safari" to tell current tab of front window to return (name as text) & linefeed & (URL as text)',
            "list": '''tell application "Safari"
 set out to {}
 repeat with i from 1 to (count of tabs of front window)
  set t to tab i of front window
  set end of out to (i as text) & ". " & (name of t) & " — " & (URL of t)
 end repeat
 set AppleScript's text item delimiters to linefeed
 return out as text
end tell''',
            "open": 'on run argv\n tell application "Safari" to tell front window to set current tab to (make new tab with properties {URL:(item 2 of argv)})\nend run',
            "switch": 'on run argv\n tell application "Safari" to tell front window to set current tab to tab ((item 2 of argv) as integer)\nend run',
            "close": 'on run argv\n tell application "Safari" to tell front window to close tab ((item 2 of argv) as integer)\nend run',
        }[action]
    return {
        "active": 'tell application "Google Chrome" to tell active tab of front window to return (title as text) & linefeed & (URL as text)',
        "list": '''tell application "Google Chrome"
 set out to {}
 repeat with i from 1 to (count of tabs of front window)
  set t to tab i of front window
  set end of out to (i as text) & ". " & (title of t) & " — " & (URL of t)
 end repeat
 set AppleScript's text item delimiters to linefeed
 return out as text
end tell''',
        "open": 'on run argv\n tell application "Google Chrome" to tell front window to make new tab with properties {URL:(item 2 of argv)}\nend run',
        "switch": 'on run argv\n tell application "Google Chrome" to set active tab index of front window to ((item 2 of argv) as integer)\nend run',
        "close": 'on run argv\n tell application "Google Chrome" to tell front window to close tab ((item 2 of argv) as integer)\nend run',
    }[action]


def _browser(action: str, browser: str = "", url: str = "", index: Any = None) -> Any:
    target = _browser_choice(browser)
    if not target:
        return "Safari or Google Chrome is not running."
    if action == "close":
        try:
            number = int(index)
            if number < 1:
                raise ValueError
        except (TypeError, ValueError):
            return "Choose a tab index from the tab list."
        return {"confirm": f"Close tab {number} in {target}? Say yes to close it, or cancel.", "action": "close_browser_tab", "args": {"browser": target, "index": number}}
    if action == "open" and not url.strip():
        return "Give me a URL to open."
    if action == "switch":
        try:
            index = int(index)
            if index < 1: raise ValueError
        except (TypeError, ValueError):
            return "Choose a tab index from the tab list."
    if action not in {"active", "list", "open", "switch"}:
        return "Choose browser active, list, open, switch or close."
    argv = (action, url) if action == "open" else (action, str(index)) if action == "switch" else ()
    try:
        result = _osascript(_browser_script(target, action), *argv)
    except (OSError, subprocess.SubprocessError):
        return f"I couldn't control {target}."
    return result.stdout.strip() or f"{target} {action} completed." if result.returncode == 0 else f"I couldn't control {target}."


def _player_running(name: str) -> bool:
    try:
        from AppKit import NSWorkspace
        return any(str(app.localizedName() or "").casefold() == name.casefold() for app in (NSWorkspace.sharedWorkspace().runningApplications() or []))
    except Exception:
        return False


def _player_state(name: str) -> str:
    script = 'tell application "Spotify" to return player state as text' if name == "Spotify" else 'tell application "Music" to return player state as text'
    try:
        result = _osascript(script)
        return result.stdout.strip().lower() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _media(action: str, player: str = "") -> str:
    if player.strip():
        key = player.strip().casefold()
        target = "Spotify" if key == "spotify" else "Music" if key in {"music", "apple music"} else ""
        if not target:
            return "Choose Spotify or Apple Music."
        if not _player_running(target):
            return f"{target} is not running."
    else:
        spotify = _player_running("Spotify")
        music = _player_running("Music")
        if spotify and _player_state("Spotify") == "playing":
            target = "Spotify"
        elif music:
            target = "Music"
        elif spotify:
            target = "Spotify"
        else:
            return "Spotify and Apple Music are not running."
    if action == "now_playing":
        body = 'return name of current track & " — " & artist of current track & " (" & (player state as text) & ")"'
    else:
        command = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track", "previous": "previous track"}.get(action)
        if command is None:
            return "Choose media now_playing, play, pause, toggle, next or previous."
        body = command
    script = f'tell application "{target}" to {body}'
    try:
        result = _osascript(script)
    except (OSError, subprocess.SubprocessError):
        return f"I couldn't control {target}."
    return result.stdout.strip() or f"{target}: {action.replace('_', ' ')}." if result.returncode == 0 else f"I couldn't control {target}."


def _finder(action: str, path: str) -> Any:
    target = str(Path(path).expanduser())
    if action == "open":
        command = ["open", target]
    elif action == "reveal":
        command = ["open", "-R", target]
    elif action == "trash":
        return {"confirm": f"Move “{target}” to Trash? Say yes to move it, or cancel.", "action": "trash_file", "args": {"path": target}}
    else:
        return "Choose Finder open, reveal or trash."
    try:
        result = _run(command, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return f"I couldn't {action} that path in Finder."
    return f"Opened {target}." if result.returncode == 0 else f"I couldn't {action} that path in Finder."


def _shortcuts(action: str, name: str = "") -> Any:
    if action == "list":
        try:
            result = _run(["shortcuts", "list"], timeout=20)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't list Apple Shortcuts."
        return result.stdout.strip() or "No Apple Shortcuts found." if result.returncode == 0 else "I couldn't list Apple Shortcuts."
    if action == "run":
        name = name.strip()
        if not name:
            return "Name the Shortcut to run."
        return {"confirm": f"Run the Shortcut “{name}”? It may change data or trigger external actions. Say yes to run it, or cancel.", "action": "run_shortcut", "args": {"name": name}}
    return "Choose Shortcuts list or run."


def _contacts(name: str) -> str:
    name = name.strip()
    if not name:
        return "Name someone to search for in Contacts."
    script = """on run argv
 tell application "Contacts"
  set matches to (people whose name contains (item 1 of argv))
  set out to {}
  repeat with p in matches
   set lineText to name of p
   try
    set phoneItems to phones of p
    if (count of phoneItems) > 0 then
     set phoneText to ""
     repeat with ph in phoneItems
      set phoneText to phoneText & (value of ph) & "; "
     end repeat
     set lineText to lineText & " — " & phoneText
    end if
   end try
   try
    set emailItems to emails of p
    if (count of emailItems) > 0 then
     set emailText to ""
     repeat with em in emailItems
      set emailText to emailText & (value of em) & "; "
     end repeat
     set lineText to lineText & " — " & emailText
    end if
   end try
   set end of out to lineText
   if (count of out) is 20 then exit repeat
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
 end tell
end run"""
    try:
        result = _osascript(script, name)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't search Apple Contacts."
    return result.stdout.strip() or "No matching contacts." if result.returncode == 0 else "I couldn't search Apple Contacts."


def _dark_mode(mode: str) -> str:
    scripts = {
        "get": (
            'tell application "System Events" to tell appearance preferences '
            "to get dark mode"
        ),
        "on": (
            'tell application "System Events" to tell appearance preferences '
            "to set dark mode to true"
        ),
        "off": (
            'tell application "System Events" to tell appearance preferences '
            "to set dark mode to false"
        ),
        "toggle": (
            'tell application "System Events" to tell appearance preferences '
            "to set dark mode to not dark mode"
        ),
    }
    if mode not in scripts:
        return "Choose Dark Mode get, on, off or toggle."
    try:
        result = _osascript(scripts[mode])
    except (OSError, subprocess.SubprocessError):
        return "I couldn't access the macOS appearance setting."
    if result.returncode != 0:
        return "I couldn't access the macOS appearance setting."
    if mode == "get":
        return (
            "Dark Mode is on."
            if result.stdout.strip().lower() == "true"
            else "Dark Mode is off."
        )
    verb = {"on": "enabled", "off": "disabled", "toggle": "toggled"}[mode]
    return f"Dark Mode {verb}."


def _wifi_device() -> str:
    try:
        result = _run(["networksetup", "-listallhardwareports"])
    except (OSError, subprocess.SubprocessError):
        return "en0"
    if result.returncode == 0:
        blocks = re.split(r"\n\s*\n", result.stdout)
        for block in blocks:
            if re.search(r"Hardware Port:\s*Wi-?Fi\b", block, re.I):
                device = re.search(r"Device:\s*(\S+)", block)
                if device:
                    return device.group(1)
    return "en0"


def _wifi(action: str) -> str:
    if action not in ("status", "on", "off"):
        return "Choose Wi-Fi status, on or off."
    device = _wifi_device()
    try:
        if action == "status":
            result = _run(["networksetup", "-getairportpower", device])
        else:
            result = _run(["networksetup", "-setairportpower", device, action])
    except (OSError, subprocess.SubprocessError):
        return "I couldn't access Wi-Fi settings."
    if result.returncode != 0:
        return "I couldn't access Wi-Fi settings."
    if action == "status":
        state = "on" if re.search(r":\s*on\b", result.stdout, re.I) else "off"
        return f"Wi-Fi is {state}."
    return f"Wi-Fi {action}."


def _battery() -> str:
    try:
        result = _run(["pmset", "-g", "batt"])
    except (OSError, subprocess.SubprocessError):
        return "I couldn't read the Mac battery status."
    if result.returncode != 0:
        return "I couldn't read the Mac battery status."
    text = result.stdout
    percentage = re.search(r"(\d+)%", text)
    source = re.search(r"Now drawing from ['\"]([^'\"]+)", text)
    state = (
        "charged"
        if re.search(r"\bcharged\b", text, re.I)
        else (
            "charging"
            if re.search(r"\bcharging\b", text, re.I)
            else (
                "not charging"
                if re.search(r"\bdischarging\b", text, re.I)
                else "charge state unknown"
            )
        )
    )
    estimate = re.search(r";\s*(\d+:\d+|\(no estimate\))", text, re.I)
    if not percentage:
        return "Mac battery status is unavailable."
    remaining = estimate.group(1) if estimate else "unknown"
    if remaining == "(no estimate)":
        remaining = "unknown"
    power = source.group(1).lower() if source else "power source unknown"
    return (
        f"Battery {percentage.group(1)}%, {power}, {state}, time remaining {remaining}."
    )


def _notify(title: str, message: str) -> str:
    if not title.strip() or not message.strip():
        return "A notification needs both a title and a message."
    script = (
        "on run argv\n"
        " display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run"
    )
    try:
        result = _osascript(script, title, message)
    except (OSError, subprocess.SubprocessError):
        return "I couldn't show the notification."
    return (
        "Notification sent."
        if result.returncode == 0
        else "I couldn't show the notification."
    )


def _gemini_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "")
    if key:
        return key
    try:
        from ultron.server import cloud_router

        return cloud_router._load_keys().get("GEMINI_API_KEY", "")
    except Exception:
        return ""


def _screen_vision(question: str) -> str:
    question = question.strip()
    if not question:
        return "What should I look for on the screen?"
    api_key = _gemini_key()
    if not api_key:
        return (
            "GEMINI_API_KEY is missing. Add it in Cloud Models settings to use "
            "screen vision."
        )

    from ultron.server import ultron_brain

    model = (
        os.environ.get("ULTRON_MACOS_VISION_MODEL")
        or ultron_brain.PROVIDERS["gemini"][2]
    )
    base_url = ultron_brain.PROVIDERS["gemini"][0].rstrip("/")
    temp_dir = Path(tempfile.mkdtemp(prefix="ultron-macos-vision-"))
    screenshot = temp_dir / "screen.jpg"
    resized = temp_dir / "screen-resized.jpg"
    try:
        try:
            captured = _run(
                ["screencapture", "-x", "-t", "jpg", str(screenshot)], timeout=20
            )
        except (OSError, subprocess.SubprocessError):
            return "Screen capture failed. Check macOS Screen Recording permission."
        if captured.returncode != 0 or not screenshot.is_file():
            return "Screen capture failed. Check macOS Screen Recording permission."
        try:
            scaled = _run(
                [
                    "sips",
                    "--resampleWidth",
                    "1280",
                    str(screenshot),
                    "--out",
                    str(resized),
                ],
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            return "I couldn't prepare the screenshot for Gemini."
        if scaled.returncode != 0 or not resized.is_file():
            return "I couldn't prepare the screenshot for Gemini."
        image = base64.b64encode(resized.read_bytes()).decode("ascii")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image}"},
                    },
                ],
            }
        ]
        try:
            response = httpx.post(
                url,
                headers=headers,
                json={"model": model, "messages": messages, "max_tokens": 800},
                timeout=45,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            spare = ultron_brain._spare_model(url, model, exc)
            if not spare:
                raise
            response = httpx.post(
                url,
                headers=headers,
                json={"model": spare, "messages": messages, "max_tokens": 800},
                timeout=45,
            )
            response.raise_for_status()
        return (
            str(response.json()["choices"][0]["message"]["content"]).strip()
            or "I couldn't make out the screen."
        )
    except (httpx.HTTPError, OSError, ValueError, KeyError, IndexError, TypeError):
        return "I couldn't analyze the screenshot with Gemini."
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def run(name: str, args: dict[str, Any], said: str) -> Any:
    """Run a low-risk macOS tool or prepare an action for confirmation."""
    if name == "macos_dark_mode":
        return _dark_mode(str(args.get("mode", "get")).lower().strip())
    if name == "macos_wifi":
        return _wifi(str(args.get("action", "status")).lower().strip())
    if name == "macos_battery":
        return _battery()
    if name == "macos_notify":
        title, message = str(args.get("title", "")), str(args.get("message", ""))
        return _notify(title, message)
    if name == "macos_screen_vision":
        return _screen_vision(str(args.get("question", "")))
    if name == "macos_sleep":
        return {
            "confirm": "Put this Mac to sleep now? Say yes to sleep, or cancel.",
            "action": "sleep",
            "args": {},
        }
    if name == "macos_send_imessage":
        recipient = str(args.get("recipient", "")).strip()
        message = str(args.get("message", "")).strip()
        if not recipient or not message:
            return "I need a recipient and message to prepare an iMessage."
        return {
            "confirm": (
                f"Send this iMessage to {recipient}: “{message}” "
                "Say yes to send it, or cancel."
            ),
            "action": "send_imessage",
            "args": {"recipient": recipient, "message": message},
        }
    if name == "macos_volume":
        return _volume(str(args.get("action", "get")).lower().strip(), args.get("level"))
    if name == "macos_brightness":
        return _brightness(str(args.get("action", "get")).lower().strip(), args.get("level"))
    if name == "macos_bluetooth":
        return _bluetooth(str(args.get("action", "status")).lower().strip())
    if name == "macos_clipboard":
        return _clipboard(str(args.get("action", "read")).lower().strip(), str(args.get("text", "")))
    if name == "macos_spotlight":
        return _spotlight(str(args.get("query", "")), str(args.get("directory", "")), args.get("limit", 15))
    if name == "macos_lock_screen":
        return {"confirm": "Lock the Mac screen now? Say yes to lock it, or cancel.", "action": "lock_screen", "args": {}}
    if name == "macos_apps":
        return _apps(str(args.get("action", "list")).lower().strip(), str(args.get("name", "")))
    if name == "macos_notes":
        return _notes(str(args.get("action", "list")).lower().strip(), str(args.get("query", "")), str(args.get("title", "")), str(args.get("body", "")))
    if name == "macos_reminders":
        return _reminders(str(args.get("action", "list")).lower().strip(), str(args.get("list", "")), str(args.get("title", "")))
    if name == "macos_calendar":
        action = str(args.get("action", "list")).lower().strip()
        return _calendar_list(args.get("days", 7)) if action == "list" else _calendar_create(args) if action == "create" else "Choose Calendar list or create."
    if name == "macos_mail":
        action = str(args.get("action", "unread")).lower().strip()
        return _mail_unread() if action == "unread" else _mail_send(args) if action == "send" else "Choose Mail unread or send."
    if name == "macos_browser":
        return _browser(str(args.get("action", "active")).lower().strip(), str(args.get("browser", "")), str(args.get("url", "")), args.get("index"))
    if name == "macos_media":
        return _media(str(args.get("action", "now_playing")).lower().strip(), str(args.get("player", "")))
    if name == "macos_finder":
        return _finder(str(args.get("action", "open")).lower().strip(), str(args.get("path", "")))
    if name == "macos_shortcuts":
        return _shortcuts(str(args.get("action", "list")).lower().strip(), str(args.get("name", "")))
    if name == "macos_contacts":
        return _contacts(str(args.get("name", "")))
    return f"Unknown macOS tool {name}."


def execute(action: str, args: dict[str, Any]) -> str:
    """Execute an action after the brain has received the user's approval."""
    if action == "sleep":
        try:
            result = _run(["pmset", "sleepnow"], timeout=15)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't put the Mac to sleep."
        return (
            "Putting the Mac to sleep."
            if result.returncode == 0
            else "I couldn't put the Mac to sleep."
        )
    if action == "send_imessage":
        recipient = str(args.get("recipient", "")).strip()
        message = str(args.get("message", "")).strip()
        if not recipient or not message:
            return "I need both a recipient and a message to send an iMessage."
        script = (
            "on run argv\n"
            ' tell application "Messages"\n'
            "  set targetService to first service whose service type is iMessage\n"
            "  set targetBuddy to buddy (item 1 of argv) of targetService\n"
            "  send (item 2 of argv) to targetBuddy\n"
            " end tell\n"
            "end run"
        )
        try:
            result = _osascript(script, recipient, message)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't send the iMessage."
        return (
            "iMessage sent."
            if result.returncode == 0
            else "I couldn't send the iMessage."
        )
    if action == "lock_screen":
        session = "/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession"
        try:
            result = _run([session, "-suspend"], timeout=15)
            if result.returncode == 0:
                return "Locked the Mac screen."
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            result = _run(["pmset", "displaysleepnow"], timeout=15)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't lock the Mac screen."
        return "Locked the Mac screen." if result.returncode == 0 else "I couldn't lock the Mac screen."
    if action == "quit_app":
        name = str(args.get("name", "")).strip()
        script = "on run argv\n tell application (item 1 of argv) to quit\nend run"
        try:
            result = _osascript(script, name)
        except (OSError, subprocess.SubprocessError):
            return f"I couldn't quit {name}."
        return f"Quit {name}." if result.returncode == 0 else f"I couldn't quit {name}."
    if action == "create_calendar_event":
        script = """on run argv
 set eventStart to date (item 2 of argv)
 set eventEnd to date (item 3 of argv)
 tell application "Calendar"
  set targetCalendar to first calendar whose name is (item 4 of argv)
  make new event at end of events of targetCalendar with properties {summary:(item 1 of argv), start date:eventStart, end date:eventEnd, description:(item 5 of argv)}
 end tell
 return "Calendar event created."
end run"""
        values = (str(args.get("title", "")), str(args.get("start", "")), str(args.get("end", "")), str(args.get("calendar", "Calendar")), str(args.get("notes", "")))
        try:
            result = _osascript(script, *values)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't create the Calendar event."
        return result.stdout.strip() or "Calendar event created." if result.returncode == 0 else "I couldn't create the Calendar event."
    if action == "send_mail":
        script = """on run argv
 tell application "Mail"
  set messageItem to make new outgoing message with properties {subject:(item 2 of argv), content:(item 3 of argv), visible:false}
  tell messageItem to make new to recipient at end of to recipients with properties {address:(item 1 of argv)}
  send messageItem
 end tell
 return "Email sent."
end run"""
        values = (str(args.get("to", "")), str(args.get("subject", "")), str(args.get("body", "")))
        try:
            result = _osascript(script, *values)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't send the email."
        return result.stdout.strip() or "Email sent." if result.returncode == 0 else "I couldn't send the email."
    if action == "close_browser_tab":
        browser = str(args.get("browser", ""))
        try:
            index = int(args.get("index", 0))
            if index < 1: raise ValueError
        except (TypeError, ValueError):
            return "Choose a valid tab index."
        try:
            result = _osascript(_browser_script(browser, "close"), "close", str(index))
        except (OSError, subprocess.SubprocessError):
            return f"I couldn't close that tab in {browser}."
        return f"Closed tab {index} in {browser}." if result.returncode == 0 else f"I couldn't close that tab in {browser}."
    if action == "trash_file":
        script = "on run argv\n tell application \"Finder\" to delete POSIX file (item 1 of argv)\nend run"
        path = str(args.get("path", ""))
        try:
            result = _osascript(script, path)
        except (OSError, subprocess.SubprocessError):
            return "I couldn't move that file to Trash."
        return "Moved the item to Trash." if result.returncode == 0 else "I couldn't move that file to Trash."
    if action == "run_shortcut":
        name = str(args.get("name", "")).strip()
        try:
            result = _run(["shortcuts", "run", name], timeout=60)
        except (OSError, subprocess.SubprocessError):
            return f"I couldn't run the Shortcut “{name}”."
        return result.stdout.strip() or f"Ran the Shortcut “{name}”." if result.returncode == 0 else f"I couldn't run the Shortcut “{name}”."
    return f"Unknown macOS action {action}."
