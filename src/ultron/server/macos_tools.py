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
    return f"Unknown macOS action {action}."
