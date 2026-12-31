"""Native macOS desktop control for Pilot (Accessibility + CoreGraphics).

This module is imported only when desktop control is enabled on Darwin. It keeps
the Windows desktop-control tool contract and confirmation behavior without
importing or changing the Windows-only implementation.
"""

from __future__ import annotations

import base64
import io
import math
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ultron.server import screen_text


def _tool(name: str, description: str, properties: dict[str, Any], required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                **({"required": list(required)} if required else {}),
            },
        },
    }


TOOLS = [
    _tool("desktop_elements", "List visible buttons, links, tabs, fields and headings in a desktop window. Use before desktop_click. Empty app means the frontmost app.", {"app": {"type": "string"}}),
    _tool("desktop_click", "Click a visible desktop item by its desktop_elements id or exact name.", {"id": {"type": "integer"}, "name": {"type": "string"}, "app": {"type": "string"}, "double": {"type": "boolean"}, "right": {"type": "boolean"}}),
    _tool("desktop_point", "Use a numbered screenshot and local vision to click a visible icon or picture that Accessibility did not name.", {"target": {"type": "string"}, "app": {"type": "string"}, "double": {"type": "boolean"}, "right": {"type": "boolean"}, "nth": {"type": "integer"}}, ["target"]),
    _tool("desktop_scroll", "Scroll over the frontmost window or a visible text target.", {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]}, "steps": {"type": "integer"}, "over": {"type": "string"}, "nth": {"type": "integer"}, "app": {"type": "string"}}, ["direction"]),
    _tool("desktop_drag", "Drag a visible item to a target in a desktop window.", {"source": {"type": "string"}, "target": {"type": "string"}, "source_nth": {"type": "integer"}, "target_nth": {"type": "integer"}, "app": {"type": "string"}}, ["source", "target"]),
    _tool("desktop_type", "Type text into a named or focused desktop field. Password fields are refused.", {"text": {"type": "string"}, "id": {"type": "integer"}, "field": {"type": "string"}, "app": {"type": "string"}}, ["text"]),
    _tool("desktop_keys", "Press a key or shortcut in a desktop app, e.g. cmd+t, cmd+shift+i, enter or escape.", {"keys": {"type": "string"}, "app": {"type": "string"}}, ["keys"]),
]
NAMES = {tool["function"]["name"] for tool in TOOLS}

_RISKY = re.compile(
    r"\b(delete|remove|erase|format|uninstall|install|send|post|publish|submit|buy|pay|purchase|order|"
    r"transfer|empty trash|empty bin|reset|sign out|log ?out|shut ?down|restart|turn off|allow|grant|accept|agree)\b"
    r"|^close( tab| window)?$",
    re.I,
)
_DROP_RISKY = re.compile(r"\b(trash|bin)\b", re.I)
_SECRET_NAME = re.compile(r"pass(word|code)|\bpin\b|otp|cvv|cvc|card number", re.I)
_OUTBOUND = re.compile(r"\b(send|post|publish|submit|reply|comment|share|buy|pay|purchase|order|transfer)\b", re.I)
_SEARCH = re.compile(r"search|address|find|filter|url|go to", re.I)
_RISKY_KEYS = {
    "cmd+q", "cmd+w", "cmd+shift+w", "cmd+delete", "cmd+shift+delete", "cmd+ctrl+q",
    "cmd+backspace", "cmd+shift+backspace",
}
_ALIASES = {"command": "cmd", "meta": "cmd", "control": "ctrl", "option": "alt", "alternate": "alt", "del": "delete", "esc": "escape"}
_MODIFIERS = ("cmd", "ctrl", "alt", "shift")
_SUBMIT_KEYS = {"return", "enter", "cmd+return", "cmd+enter"}
_BROWSERS = {"safari", "google chrome", "chrome", "firefox", "brave browser", "brave", "microsoft edge", "edge", "arc"}

HALT = lambda: False  # Pilot replaces this during a run.
GLIDE = False
CURSOR: dict[str, Any] = {"x": 0, "y": 0, "state": "idle", "verb": "", "label": "", "step": 0, "typed": "", "target": None, "target_t": 0.0, "click_t": 0.0, "hidden": False, "linger": 0.0}


class AccessibilityUnavailable(RuntimeError):
    pass


class ScreenCaptureUnavailable(RuntimeError):
    pass


@dataclass
class Element:
    name: str
    role: str
    subrole: str
    x: int
    y: int
    w: int
    h: int
    ref: Any

    @property
    def secure(self) -> bool:
        return self.role == "AXSecureTextField" or self.subrole == "AXSecureTextField"


_SHOWN: dict[tuple[int, str], list[Element]] = {}


def _ax():
    try:
        import ApplicationServices as AS
        return AS
    except ImportError as exc:
        raise AccessibilityUnavailable(
            "macOS Accessibility support is unavailable. Install pyobjc-framework-ApplicationServices and try again."
        ) from exc


def _quartz():
    try:
        import Quartz
        return Quartz
    except ImportError as exc:
        raise RuntimeError("CoreGraphics support is unavailable. Install the macOS PyObjC frameworks.") from exc


def _trusted() -> bool:
    try:
        return bool(_ax().AXIsProcessTrusted())
    except Exception:
        return False


_TERM_APP_NAMES = {
    "apple_terminal": "Terminal",
    "iterm.app": "iTerm2",
    "vscode": "Visual Studio Code",
    "warpterminal": "Warp",
    "wezterm": "WezTerm",
    "ghostty": "Ghostty",
}


def _host_app_name() -> str:
    """Best-effort name of the macOS host app that holds TCC permissions."""
    term = os.environ.get("TERM_PROGRAM", "").strip()
    if term:
        mapped = _TERM_APP_NAMES.get(term.casefold())
        if mapped:
            return mapped
        cleaned = term[:-4] if term.casefold().endswith(".app") else term
        if cleaned:
            return cleaned
    return "Terminal (or the app running Ultron)"


def _permission_message() -> str:
    host = _host_app_name()
    return (
        f"macOS Accessibility permission is missing for {host}. "
        f"Enable {host} in System Settings > Privacy & Security > Accessibility, "
        "then restart Ultron and retry."
    )


def _require_accessibility() -> None:
    if not _trusted():
        raise AccessibilityUnavailable(_permission_message())


def _copy(element: Any, attribute: str, default: Any = None) -> Any:
    try:
        result = _ax().AXUIElementCopyAttributeValue(element, attribute, None)
    except Exception:
        return default
    if isinstance(result, tuple):
        if len(result) >= 2 and result[0] == 0:
            return result[1]
        return default
    return result if result is not None else default


def _copy_values(element: Any, attribute: str, limit: int = 500) -> list[Any]:
    try:
        result = _ax().AXUIElementCopyAttributeValues(element, attribute, 0, limit, None)
    except Exception:
        return []
    if isinstance(result, tuple):
        return list(result[1] or []) if len(result) >= 2 and result[0] == 0 else []
    return list(result or [])


def _value(value: Any, kind: Any) -> Any:
    if value is None:
        return None
    try:
        result = _ax().AXValueGetValue(value, kind, None)
        if isinstance(result, tuple):
            return result[-1] if result and result[0] else None
        return result
    except Exception:
        return None


def _rect(ref: Any) -> tuple[int, int, int, int]:
    AS = _ax()
    position = _value(_copy(ref, "AXPosition"), AS.kAXValueCGPointType)
    size = _value(_copy(ref, "AXSize"), AS.kAXValueCGSizeType)
    if position is None or size is None:
        return 0, 0, 0, 0
    try:
        return round(position.x), round(position.y), max(0, round(size.width)), max(0, round(size.height))
    except AttributeError:
        return 0, 0, 0, 0


def _workspace():
    from AppKit import NSWorkspace
    return NSWorkspace.sharedWorkspace()


def _front_app():
    return _workspace().frontmostApplication()


def _app_label(app: Any) -> str:
    try:
        return str(app.localizedName() or "")
    except Exception:
        return ""


def active_browser_app() -> str:
    """Return the frontmost app name when it is a known browser, else empty."""
    app = _front_app()
    name = _app_label(app)
    return name if name.casefold() in _BROWSERS else ""


def _find_app(name: str):
    apps = list(_workspace().runningApplications() or [])
    want = (name or "").strip().casefold()
    front = _front_app()
    if not want or want in {"active", "current", "this", "frontmost"}:
        return front
    aliases = {
        "chrome": {"google chrome", "chrome"}, "google chrome": {"google chrome", "chrome"},
        "edge": {"microsoft edge", "edge"}, "microsoft edge": {"microsoft edge", "edge"},
        "vs code": {"visual studio code", "code"}, "vscode": {"visual studio code", "code"},
    }
    wants = aliases.get(want, {want})
    for app in apps:
        label = _app_label(app).casefold()
        try:
            bundle = str(app.bundleIdentifier() or "").casefold()
        except Exception:
            bundle = ""
        if label in wants or any(w in bundle for w in wants):
            return app
    return None


def app_window(app: str = "") -> Any:
    """Accessibility window for an app name, or its frontmost window."""
    running = _find_app(app)
    if running is None:
        return None
    element = _ax().AXUIElementCreateApplication(int(running.processIdentifier()))
    windows = _copy_values(element, "AXWindows", 80)
    if windows:
        return windows[0]
    return _copy(element, "AXFocusedWindow")


def _window(app: str = "") -> Any:
    return app_window(app)


def _window_name(win: Any, app: str = "") -> str:
    return str(_copy(win, "AXTitle", "") or app or _app_label(_front_app()) or "the active window")


def focus(app: str = "") -> bool:
    """Activate a named app, or keep the current frontmost app focused."""
    running = _find_app(app)
    if running is None:
        return False
    try:
        from AppKit import NSApplicationActivateIgnoringOtherApps
        return bool(running.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
    except Exception:
        return False


def _walk(win: Any, limit: int = 500) -> list[Element]:
    out: list[Element] = []
    stack, seen = [win], set()
    clickable = {"AXButton", "AXLink", "AXMenuItem", "AXTab", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXComboBox", "AXTextField", "AXSecureTextField", "AXTextArea", "AXDisclosureTriangle", "AXIncrementor", "AXSlider", "AXRow", "AXCell"}
    while stack and len(seen) < limit:
        ref = stack.pop()
        marker = id(ref)
        if marker in seen:
            continue
        seen.add(marker)
        role = str(_copy(ref, "AXRole", "") or "")
        subrole = str(_copy(ref, "AXSubrole", "") or "")
        name = str(_copy(ref, "AXTitle", "") or _copy(ref, "AXDescription", "") or "").strip()
        x, y, w, h = _rect(ref)
        visible = _copy(ref, "AXVisible", True) is not False
        if visible and name and (role in clickable or role in {"AXHeading", "AXStaticText"}) and w >= 0 and h >= 0:
            out.append(Element(name[:120], role, subrole, x + w // 2, y + h // 2, w, h, ref))
        children = _copy_values(ref, "AXChildren", max(1, limit - len(seen)))
        stack.extend(reversed(children))
    return out[:150]


def _find(win: Any, name: str) -> Element | None:
    want = name.casefold().strip()
    if not want:
        return None
    elements = _walk(win)
    exact = next((e for e in elements if e.name.casefold().strip() == want), None)
    if exact:
        return exact
    matches = [e for e in elements if want in e.name.casefold()]
    return min(matches, key=lambda e: len(e.name)) if matches else None


def _listed(app: str, win: Any) -> list[Element]:
    running = _find_app(app)
    pid = int(running.processIdentifier()) if running else 0
    return _SHOWN.get((pid, _window_name(win, app)), [])


def shown_name(app: str, n: Any) -> str:
    try:
        _require_accessibility()
        win = _window(app)
        shown = _listed(app, win) if win is not None else []
        return shown[n - 1].name if isinstance(n, int) and 1 <= n <= len(shown) else ""
    except AccessibilityUnavailable:
        return ""


def switch_to_tab(site: str) -> bool:
    """Focus a browser tab whose visible accessible title contains *site*."""
    want = re.sub(r"^www\.", "", str(site).casefold().strip()).split(".")[0]
    if len(want) < 2:
        return False
    app = active_browser_app()
    if not app or not focus(app):
        return False
    try:
        _require_accessibility()
        win = _window(app)
        if win is None:
            return False
        for item in _walk(win):
            if item.role in {"AXTab", "AXRadioButton", "AXButton"} and want in item.name.casefold():
                _press_element(item)
                return True
    except Exception:
        return False
    return False


def _post(event: Any) -> None:
    _quartz().CGEventPost(_quartz().kCGHIDEventTap, event)


def _point(x: float, y: float):
    return _quartz().CGPointMake(float(x), float(y))


def _mouse_move(x: int, y: int) -> None:
    Q = _quartz()
    _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, _point(x, y), Q.kCGMouseButtonLeft))


def _glide(x: int, y: int) -> None:
    try:
        event = _quartz().CGEventCreate(None)
        start = _quartz().CGEventGetLocation(event)
        x0, y0 = float(start.x), float(start.y)
    except Exception:
        x0, y0 = float(x), float(y)
    CURSOR["state"] = "flying"
    for i in range(1, 25):
        if HALT():
            return
        t = i / 24
        eased = t * t * (3 - 2 * t)
        px, py = round(x0 + (x - x0) * eased), round(y0 + (y - y0) * eased)
        _mouse_move(px, py)
        CURSOR.update(x=px, y=py)
        time.sleep(0.008)


def click_at(x: int, y: int, *, double: bool = False, right: bool = False) -> None:
    Q = _quartz()
    if GLIDE:
        _glide(int(x), int(y))
        if HALT():
            return
        CURSOR.update(x=x, y=y, state="click", click_t=time.time())
    _mouse_move(int(x), int(y))
    button = Q.kCGMouseButtonRight if right else Q.kCGMouseButtonLeft
    down = Q.kCGEventRightMouseDown if right else Q.kCGEventLeftMouseDown
    up = Q.kCGEventRightMouseUp if right else Q.kCGEventLeftMouseUp
    for _ in range(2 if double else 1):
        _post(Q.CGEventCreateMouseEvent(None, down, _point(x, y), button))
        time.sleep(0.025)
        _post(Q.CGEventCreateMouseEvent(None, up, _point(x, y), button))
        time.sleep(0.045)


def scroll(x: int, y: int, direction: str, steps: int) -> None:
    Q = _quartz()
    _mouse_move(int(x), int(y))
    delta = max(1, min(20, int(steps))) * (1 if direction in {"up", "right"} else -1)
    event = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 2, delta if direction in {"up", "down"} else 0, delta if direction in {"left", "right"} else 0)
    _post(event)


def drag(start: tuple[int, int], end: tuple[int, int]) -> None:
    Q = _quartz()
    x0, y0 = map(int, start)
    x1, y1 = map(int, end)
    _mouse_move(x0, y0)
    _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventLeftMouseDown, _point(x0, y0), Q.kCGMouseButtonLeft))
    try:
        for i in range(1, 21):
            if HALT():
                return
            t = i / 20
            x, y = round(x0 + (x1 - x0) * t), round(y0 + (y1 - y0) * t)
            _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventLeftMouseDragged, _point(x, y), Q.kCGMouseButtonLeft))
            time.sleep(0.01)
    finally:
        _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventLeftMouseUp, _point(x1, y1), Q.kCGMouseButtonLeft))


_KEYS = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51,
    "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    "[": 33, "]": 30, "-": 27, "=": 24, ",": 43, ".": 47, "/": 44, "\\": 42,
}
_KEYS.update({chr(ord("a") + i): code for i, code in enumerate([0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6])})
_KEYS.update({str(i): code for i, code in enumerate([29, 18, 19, 20, 21, 23, 22, 26, 28, 25])})
_KEYS.update({f"f{i}": code for i, code in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111], 1)})
_FLAG = {"shift": "kCGEventFlagMaskShift", "ctrl": "kCGEventFlagMaskControl", "alt": "kCGEventFlagMaskAlternate", "cmd": "kCGEventFlagMaskCommand"}


def _normalize_keys(combo: str) -> list[str]:
    return [_ALIASES.get(part.strip().lower(), part.strip().lower()) for part in combo.replace(" ", "").split("+") if part.strip()]


def _canonical(combo: str) -> str:
    parts = _normalize_keys(combo)
    return "+".join(sorted((p for p in parts if p in _MODIFIERS), key=_MODIFIERS.index) + [p for p in parts if p not in _MODIFIERS])


def _risky_combo(combo: str) -> bool:
    canonical = _canonical(combo)
    return canonical in _RISKY_KEYS


def press(combo: str) -> None:
    Q = _quartz()
    parts = _normalize_keys(combo)
    if not parts:
        raise ValueError("Say which key to press.")
    flags = 0
    for part in parts:
        if part in _FLAG:
            flags |= getattr(Q, _FLAG[part])
    keys = [part for part in parts if part not in _MODIFIERS]
    if len(keys) != 1:
        raise ValueError("Use one key with optional cmd, ctrl, option or shift modifiers.")
    key = keys[0]
    if key not in _KEYS:
        raise ValueError(f"Unknown key: {key}")
    if HALT():
        return
    down = Q.CGEventCreateKeyboardEvent(None, _KEYS[key], True)
    Q.CGEventSetFlags(down, flags)
    _post(down)
    up = Q.CGEventCreateKeyboardEvent(None, _KEYS[key], False)
    Q.CGEventSetFlags(up, flags)
    _post(up)


def type_text(text: str, newline: str = "return") -> None:
    Q = _quartz()
    for char in str(text):
        if HALT():
            return
        if GLIDE:
            CURSOR.update(state="typing", typed=CURSOR.get("typed", "") + char)
        if char == "\n":
            press(newline)
            continue
        down = Q.CGEventCreateKeyboardEvent(None, 0, True)
        Q.CGEventKeyboardSetUnicodeString(down, len(char), char)
        _post(down)
        up = Q.CGEventCreateKeyboardEvent(None, 0, False)
        Q.CGEventKeyboardSetUnicodeString(up, len(char), char)
        _post(up)
        time.sleep(0.004)


def aim(element: Element) -> None:
    if GLIDE and element.w and element.h:
        CURSOR.update(target=(element.x - element.w // 2, element.y - element.h // 2, element.x + element.w // 2, element.y + element.h // 2), target_t=time.time())


def _press_element(element: Element, double: bool = False, right: bool = False) -> None:
    if HALT():
        return
    click_at(element.x, element.y, double=double, right=right)


def _cursor_position() -> tuple[int, int]:
    Q = _quartz()
    point = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return round(point.x), round(point.y)


def _capture() -> Any:
    Q = _quartz()
    if hasattr(Q, "CGPreflightScreenCaptureAccess") and not Q.CGPreflightScreenCaptureAccess():
        host = _host_app_name()
        raise ScreenCaptureUnavailable(
            f"Screen Recording permission is missing for {host}. "
            f"Enable {host} in System Settings > Privacy & Security > Screen Recording, "
            "then restart Ultron and retry."
        )
    directory = Path(tempfile.mkdtemp(prefix="ultron-pilot-"))
    path = directory / "screen.jpg"
    try:
        result = subprocess.run(["screencapture", "-x", "-t", "jpg", str(path)], capture_output=True, text=True, timeout=20, check=False, shell=False)
        if result.returncode or not path.is_file() or path.stat().st_size == 0:
            raise ScreenCaptureUnavailable("Screen Recording permission is missing or macOS could not capture the screen. Check System Settings > Privacy & Security > Screen Recording.")
        from PIL import Image
        image = Image.open(path).convert("RGB")
        return directory, image
    except Exception:
        import shutil
        shutil.rmtree(directory, ignore_errors=True)
        raise


def _locate(win: Any, target: str, nth: Any = None) -> tuple[int, int, str] | str:
    elements = [e for e in _walk(win) if e.w and e.h][:150]
    if any(e.secure or _SECRET_NAME.search(e.name) for e in elements):
        return "A password or verification field is visible, so I won't analyze or click the screenshot. Click it yourself."
    try:
        directory, image = _capture()
    except ScreenCaptureUnavailable as exc:
        return str(exc)
    try:
        lines = screen_text.ocr(image)
        if lines is not None and screen_text.asks_for_secret(lines):
            return "A password or verification field is visible, so I won't analyze or click the screenshot. Click it yourself."
        from PIL import ImageDraw, ImageFont
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default()
        try:
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().frame()
            sx = image.width / max(1.0, float(frame.size.width))
            sy = image.height / max(1.0, float(frame.size.height))
        except Exception:
            sx = sy = 1.0
        for i, element in enumerate(elements, 1):
            x = max(0, min(image.width - 18, round((element.x - element.w // 2) * sx)))
            y = max(0, min(image.height - 18, round((element.y - element.h // 2) * sy)))
            draw.rectangle((x, y, x + 18, y + 17), fill=(220, 0, 0))
            draw.text((x + 3, y), str(i), fill="white", font=font)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=84)
        from ultron.server import vision_mode
        occurrence = f" Choose occurrence {int(nth)} if it appears more than once." if isinstance(nth, int) and nth > 0 else ""
        answer = vision_mode.look(base64.b64encode(buf.getvalue()).decode(), target, prompt=f'Small red numbered tags mark clickable screen items. Which tag is on "{target}"?{occurrence} Answer with only the number or NONE.', local=False, prefer="nano-omni")
        match = re.search(r"\d+", answer or "")
        if not match or not 1 <= int(match[0]) <= len(elements):
            return f'I looked but could not locate “{target}” in {_window_name(win)}.'
        element = elements[int(match[0]) - 1]
        return element.x, element.y, element.name
    finally:
        import shutil
        shutil.rmtree(directory, ignore_errors=True)


def _enter_sends(win: Any) -> str:
    focused = _copy(_ax().AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    if focused is None:
        return ""
    role = str(_copy(focused, "AXRole", "") or "")
    name = str(_copy(focused, "AXTitle", "") or _copy(focused, "AXDescription", "") or "")
    if role not in {"AXTextField", "AXTextArea", "AXComboBox", "AXWebArea"} or _SEARCH.search(name):
        return ""
    app_name = _app_label(_front_app()).casefold()
    if app_name in _BROWSERS or role == "AXWebArea" or any(_OUTBOUND.search(e.name) for e in _walk(win)):
        return f'the text field “{name[:40]}”' if name else "this text field"
    return ""


def _confirm(message: str, action: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"confirm": message, "action": action, "args": args}


def run(name: str, args: dict[str, Any], said: str) -> Any:
    """Run a read/safe action or return the established confirmation dictionary."""
    try:
        _require_accessibility()
        app = str(args.get("app", "") or "")
        if name == "desktop_keys":
            combo = _canonical(str(args.get("keys", "")))
            if not combo:
                return "Say which key to press."
            if _risky_combo(combo):
                return _confirm(f"I'm about to press {combo} in {app or 'the active window'}. That can close or delete things. Say yes to press it, or cancel.", "keys", {"keys": combo, "app": app})
            if combo in _SUBMIT_KEYS:
                win = _window(app)
                why = _enter_sends(win) if win is not None else ""
                if why:
                    return _confirm(f"I'm about to press {combo} in {_window_name(win, app)}. With {why} there, that may send, post or submit what's typed. Say yes to press it, or cancel.", "keys", {"keys": combo, "app": app})
            return execute("keys", {"keys": combo, "app": app})

        win = _window(app)
        if win is None:
            return f"I can't see a window for {app or 'the active app'}. Is it open?"
        title = _window_name(win, app)
        elements = _walk(win)
        if name == "desktop_elements":
            _SHOWN[(int(_find_app(app).processIdentifier()), title)] = elements
            items = [f"#{i} {e.role.removeprefix('AX')} {e.name[:60]}" for i, e in enumerate(elements, 1)]
            texts = [e.name for e in elements if e.role in {"AXStaticText", "AXHeading"}][:15]
            page = {"window": title, "elements": items}
            if texts:
                page["text"] = texts
            return {"page": page}
        if name == "desktop_click":
            n = args.get("id")
            element = elements[n - 1] if isinstance(n, int) and 1 <= n <= len(elements) else (_find(win, str(args.get("name", ""))) if n is None else None)
            target = element.name if element else str(args.get("name", ""))
            if element is None:
                return f'I could not find “{target}” in {title}. Try desktop_elements first.'
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            payload = {"name": element.name, "app": app, "double": bool(args.get("double")), "right": bool(args.get("right"))}
            if element.role not in {"AXTextField", "AXTextArea", "AXComboBox", "AXSecureTextField"} and _RISKY.search(target):
                return _confirm(f'I\'m about to click “{target}” in {title}. That may delete, send, buy, install or change something. Say yes to click it, or cancel.', "click", payload)
            aim(element)
            _press_element(element, payload["double"], payload["right"])
            return f'Clicked “{target}” in {title}.'
        if name == "desktop_point":
            target = str(args.get("target", "")).strip()[:200]
            if not target:
                return "Say what to click."
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            spot = _locate(win, target, args.get("nth"))
            if not isinstance(spot, tuple):
                return spot
            x, y, written = spot
            payload = {"name": target, "app": app, "at": [x, y], "double": bool(args.get("double")), "right": bool(args.get("right"))}
            if _RISKY.search(target) or _RISKY.search(written):
                payload.pop("at", None)
                payload.update(find=target, seen=written, nth=args.get("nth"))
                return _confirm(f'I\'m about to click “{target}” in {title}. That may delete, send, buy, install or change something. Say yes to click it, or cancel.', "click", payload)
            click_at(x, y, double=payload["double"], right=payload["right"])
            return f'Clicked “{target}” in {title}.'
        if name == "desktop_scroll":
            direction = str(args.get("direction", "")).lower()
            if direction not in {"up", "down", "left", "right"}:
                return "Say which way to scroll: up, down, left or right."
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            element = _find(win, str(args.get("over", ""))) if args.get("over") else None
            x, y = (element.x, element.y) if element else _cursor_position()
            steps = max(1, min(20, int(args.get("steps", 3))))
            scroll(x, y, direction, steps)
            return f"Scrolled {direction} in {title}."
        if name == "desktop_drag":
            source, target = str(args.get("source", "")).strip(), str(args.get("target", "")).strip()
            if not source or not target:
                return "Say what to drag and where to drop it."
            start, end = _find(win, source), _find(win, target)
            if start is None or end is None:
                return f"I could not find the drag source or target in {title}. Try desktop_elements first."
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            payload = {"source": source, "target": target, "app": app, "seen": [start.name, end.name]}
            if any(_RISKY.search(word) or _DROP_RISKY.search(word) for word in (source, target, start.name, end.name)):
                return _confirm(f'I\'m about to drag “{source}” onto “{target}” in {title}. That may delete, send or move something. Say yes to drag it, or cancel.', "drag", payload)
            drag((start.x, start.y), (end.x, end.y))
            return f'Dragged “{source}” onto “{target}” in {title}.'
        if name == "desktop_type":
            text = str(args.get("text", ""))[:2000]
            field = str(args.get("field", "") or "")
            if _SECRET_NAME.search(field):
                return "I don't type passwords, PINs, codes or card numbers. Please type that yourself."
            focused = _copy(_ax().AXUIElementCreateSystemWide(), "AXFocusedUIElement")
            element = None
            if args.get("id") is not None:
                n = args["id"]
                element = elements[n - 1] if isinstance(n, int) and 1 <= n <= len(elements) else None
            elif field:
                element = _find(win, field)
            else:
                role = str(_copy(focused, "AXRole", "") or "") if focused is not None else ""
                element = Element(str(_copy(focused, "AXTitle", "") or ""), role, str(_copy(focused, "AXSubrole", "") or ""), 0, 0, 0, 0, focused) if focused is not None else None
            if element is None:
                return f"I couldn't find a field called {field or str(args.get('id', ''))} in {title}." if field or args.get("id") is not None else "I couldn't identify the focused text field. Click it yourself and try again."
            if element.secure or _SECRET_NAME.search(element.name):
                return "That's a password field, so I won't type into it. Please type it yourself."
            if element.ref is not None and element.ref == focused and _copy(element.ref, "AXRole") not in {"AXTextField", "AXTextArea", "AXComboBox", "AXWebArea"}:
                return "I couldn't verify a text field is focused, so I won't type. Click the field yourself."
            if field or args.get("id") is not None:
                if app and not focus(app):
                    return f"I couldn't focus {title}. Is it open?"
                _press_element(element)
            # If AX does not expose text controls, use local OCR to refuse secret prompts.
            if not any(e.role in {"AXTextField", "AXTextArea", "AXComboBox", "AXSecureTextField"} for e in elements):
                try:
                    _directory, image = _capture()
                    import shutil
                    shutil.rmtree(_directory, ignore_errors=True)
                    lines = screen_text.ocr(image)
                    if lines is None or screen_text.asks_for_secret(lines):
                        return "A password or verification prompt may be on screen, so I won't type. Please type it yourself."
                except ScreenCaptureUnavailable as exc:
                    return str(exc)
            newline = "shift+return" if "\n" in text and _enter_sends(win) else "return"
            type_text(text, newline=newline)
            return f"Typed into {field or title}."
        return f"Unknown desktop tool {name}"
    except AccessibilityUnavailable as exc:
        return str(exc)
    except ScreenCaptureUnavailable as exc:
        return str(exc)
    except Exception as exc:
        return f"I couldn't control that macOS window: {type(exc).__name__}. Check Accessibility permission and try again."


def execute(action: str, args: dict[str, Any]) -> str:
    """Execute an action only after the caller has accepted its confirmation."""
    try:
        _require_accessibility()
        app = str(args.get("app", "") or "")
        if action == "keys":
            if app and not focus(app):
                return f"I couldn't focus {app}. Is it open?"
            press(str(args.get("keys", "")))
            return f"Pressed {args.get('keys', '')}" + (f" in {app}." if app else ".")
        win = _window(app)
        if win is None:
            return "That window is gone."
        title = _window_name(win, app)
        if action == "click":
            if args.get("find"):
                spot = _locate(win, str(args["find"]), args.get("nth"))
                if not isinstance(spot, tuple) or spot[2] != args.get("seen", ""):
                    return "The window changed since I asked, so I did nothing. Ask me again."
                x, y = spot[:2]
            elif args.get("at"):
                x, y = map(int, args["at"])
            else:
                element = _find(win, str(args.get("name", "")))
                if element is None:
                    return f'“{args.get("name", "") }” is no longer there.'
                x, y = element.x, element.y
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            click_at(x, y, double=bool(args.get("double")), right=bool(args.get("right")))
            return f'Clicked “{args.get("name", args.get("find", "item"))}” in {title}.'
        if action == "drag":
            start, end = _find(win, str(args.get("source", ""))), _find(win, str(args.get("target", "")))
            if start is None or end is None or args.get("seen") and [start.name, end.name] != args["seen"]:
                return "The window changed since I asked, so I did nothing. Ask me again."
            if app and not focus(app):
                return f"I couldn't focus {title}. Is it open?"
            drag((start.x, start.y), (end.x, end.y))
            return f'Dragged “{args["source"]}” onto “{args["target"]}” in {title}.'
        return f"Unknown desktop action {action}"
    except AccessibilityUnavailable as exc:
        return str(exc)
    except Exception as exc:
        return f"I couldn't control that macOS window: {type(exc).__name__}. Check Accessibility permission and try again."

