import json
import threading
import time

import httpx

from ultron.server import ultron_brain as b


class Response:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload or {}, text
    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=httpx.Request("POST", "https://x"), response=httpx.Response(self.status_code, text=self.text))
    def json(self): return self._payload


def test_gemini_omits_reasoning_effort_and_openrouter_refusal_cached(monkeypatch):
    monkeypatch.setattr(b, "_endpoint", lambda model: ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {"Authorization": "Bearer k"}, "gemini-test"))
    bodies = []
    def post(url, json, **kwargs):
        bodies.append(dict(json))
        return Response(payload={"choices": [{"message": {"content": "ok"}}]})
    monkeypatch.setattr(b.httpx, "post", post)
    out = b._chat([{"role": "user", "content": "hi"}], tools=False)
    assert out["content"] == "ok"
    assert ["reasoning_effort" in body for body in bodies] == [False]

    monkeypatch.setattr(b, "_endpoint", lambda model: ("https://openrouter.ai/api/v1/chat/completions", {"Authorization": "Bearer k"}, "or-test"))
    b._REASONING_EFFORT_REFUSED_MODELS.discard("or-test")
    or_bodies = []
    def or_post(url, json, **kwargs):
        or_bodies.append(dict(json))
        return Response(400, text="unsupported reasoning_effort") if len(or_bodies) == 1 else Response(payload={"choices": [{"message": {"content": "ok"}}]})
    monkeypatch.setattr(b.httpx, "post", or_post)
    out = b._chat([{"role": "user", "content": "hi"}], tools=False)
    assert out["content"] == "ok"
    assert ["reasoning_effort" in body for body in or_bodies] == [True, False]
    assert or_bodies[0]["reasoning_effort"] == "none"
    assert not b._accepts_reasoning_effort("https://openrouter.ai/api/v1/chat/completions", {"Authorization": "Bearer k"}, "or-test")
    b._REASONING_EFFORT_REFUSED_MODELS.discard("or-test")


def _instant(monkeypatch, platform, said):
    monkeypatch.setattr(b.sys, "platform", platform)
    calls = []
    def run(conv, name, args, text=""):
        calls.append((name, args)); return "Output volume 50%."
    monkeypatch.setattr(b, "_run_tool", run)
    return b._instant("c", said), calls


def test_darwin_instant_routes_native_tools(monkeypatch):
    _, calls = _instant(monkeypatch, "darwin", "set volume to 40")
    assert calls == [("macos_volume", {"action": "set", "level": 40})]
    _, calls = _instant(monkeypatch, "darwin", "mute")
    assert calls == [("macos_volume", {"action": "mute"})]
    _, calls = _instant(monkeypatch, "darwin", "unmute")
    assert calls == [("macos_volume", {"action": "unmute"})]
    _, calls = _instant(monkeypatch, "darwin", "play music")
    assert calls == [("macos_media", {"action": "play"})]
    _, calls = _instant(monkeypatch, "darwin", "next song")
    assert calls == [("macos_media", {"action": "next"})]
    _, calls = _instant(monkeypatch, "darwin", "previous song")
    assert calls == [("macos_media", {"action": "previous"})]
    _, calls = _instant(monkeypatch, "darwin", "set brightness to 65")
    assert calls == [("macos_brightness", {"action": "set", "level": 65})]
    _, calls = _instant(monkeypatch, "darwin", "lock screen")
    assert calls == [("macos_lock_screen", {})]
    _, calls = _instant(monkeypatch, "darwin", "open Safari")
    assert calls == [("macos_apps", {"action": "launch", "name": "Safari"})]


def test_volume_step_native_and_windows_routing_preserved(monkeypatch):
    _, calls = _instant(monkeypatch, "darwin", "volume up")
    assert calls == [("macos_volume", {"action": "get"}), ("macos_volume", {"action": "set", "level": 60})]
    _, calls = _instant(monkeypatch, "win32", "mute")
    assert calls == [("media_control", {"action": "mute"})]


def test_prefetch_skips_native_app_and_missing_accessibility(monkeypatch):
    monkeypatch.setattr(b.sys, "platform", "darwin")
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    called = []
    monkeypatch.setattr(b, "_run_tool", lambda *args: called.append(args) or "elements")
    assert b._prefetch("c", "open Safari") is None
    monkeypatch.setattr("ultron.server.macos_desktop_control._trusted", lambda: False)
    assert b._prefetch("c", "click the Sign In button") is None
    assert called == []


def _prepare_reply(monkeypatch, tool_names, capture):
    monkeypatch.setattr(b, "_instant", lambda *a: None)
    monkeypatch.setattr(b, "_prefetch", lambda *a: None)
    monkeypatch.setattr(b, "hud_listening", lambda: False)
    monkeypatch.setattr(b, "_adhd_on", lambda: False)
    from ultron.server import assistant_tools, pilot_mode
    monkeypatch.setattr(assistant_tools, "is_own_echo", lambda text: False)
    monkeypatch.setattr(assistant_tools, "memory_facts", lambda: [])
    monkeypatch.setattr(pilot_mode, "active", lambda: False)
    monkeypatch.setattr(b, "_chat_stream", lambda convo, *a, **k: _one_round(convo, tool_names, capture))
    monkeypatch.setattr(b, "_run_tool", lambda conv, name, args, said="": name)


def _one_round(convo, names, capture):
    if not any(m.get("role") == "tool" for m in convo):
        calls = [{"id": str(i), "function": {"name": n, "arguments": "{}"}} for i, n in enumerate(names)]
        if capture is not None: capture.append(convo)
        if False: yield ""
        return {"content": "", "tool_calls": calls}
    if capture is not None: capture.append(convo)
    if False: yield ""
    return {"content": "All set.", "tool_calls": None}


def test_tool_round_parallel_results_stay_in_original_order(monkeypatch):
    capture = []
    _prepare_reply(monkeypatch, ["macos_battery", "macos_bluetooth"], capture)
    active = 0
    peak = 0
    lock = threading.Lock()
    def run(conv, name, args, said=""):
        nonlocal active, peak
        with lock: active += 1; peak = max(peak, active)
        time.sleep(.02)
        with lock: active -= 1
        return name
    monkeypatch.setattr(b, "_run_tool", run)
    events = list(b.reply_events("test", [{"role": "user", "content": "status details please"}]))
    tools = [m["content"] for m in capture[-1] if m.get("role") == "tool"]
    assert tools == ["macos_battery", "macos_bluetooth"]
    assert peak == 2
    assert sum(e == {"type": "effort", "level": "normal", "round": 1} for e in events) == 1


def test_desktop_tool_round_uses_sequential_execution(monkeypatch):
    capture = []
    _prepare_reply(monkeypatch, ["desktop_elements", "macos_battery"], capture)
    active = 0
    peak = 0
    lock = threading.Lock()
    def run(conv, name, args, said=""):
        nonlocal active, peak
        with lock: active += 1; peak = max(peak, active)
        time.sleep(.01)
        with lock: active -= 1
        return name
    monkeypatch.setattr(b, "_run_tool", run)
    list(b.reply_events("test", [{"role": "user", "content": "status details please"}]))
    assert peak == 1
    assert [m["content"] for m in capture[-1] if m.get("role") == "tool"] == ["desktop_elements", "macos_battery"]


def test_gemini_default_and_spare_models_use_live_ids():
    assert b.PROVIDERS["gemini"][2] == "gemini-2.5-flash"
    assert b.SPARE_MODELS["gemini-2.5-flash"] == "gemini-3.5-flash-lite"


def test_persistent_http_client_is_reused_for_chat_and_stream(monkeypatch):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        if body.get("stream"):
            line = "data: " + json.dumps({"model": "gemini-2.5-flash", "choices": [{"delta": {"content": "Hi."}}]})
            return httpx.Response(200, text=f"{line}\n\ndata: [DONE]\n")
        return httpx.Response(200, json={"model": "gemini-2.5-flash", "choices": [{"message": {"content": "Hi."}}]})

    shared = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(b, "_HTTP_CLIENT", shared)
    monkeypatch.setattr(
        b,
        "_endpoint",
        lambda m: ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {"Authorization": "Bearer k"}, "gemini-2.5-flash"),
    )
    assert b._http_client() is shared
    out = b._chat([{"role": "user", "content": "ping"}], tools=False)
    assert out["content"] == "Hi."
    streamed = "".join(b._chat_stream([{"role": "user", "content": "ping"}], own_browser=False))
    assert streamed == "Hi."
    assert seen == ["gemini-2.5-flash", "gemini-2.5-flash"]
    shared.close()


def test_spare_model_cooldown_skips_dead_primary_until_expiry(monkeypatch):
    url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    asked = []
    now = [1000.0]

    def handler(request):
        body = json.loads(request.content)
        asked.append(body["model"])
        if body["model"] == "gemini-2.5-flash" and len(asked) == 1:
            return httpx.Response(429)
        line = "data: " + json.dumps({"model": body["model"], "choices": [{"delta": {"content": "Ok."}}]})
        return httpx.Response(200, text=f"{line}\n\ndata: [DONE]\n")

    shared = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(b, "_HTTP_CLIENT", shared)
    monkeypatch.setattr(b.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        b,
        "_endpoint",
        lambda m: (url, {"Authorization": "Bearer k"}, "gemini-2.5-flash" if m == b.CLOUD_MODEL else m),
    )

    # First turn: primary 429s -> spare answers -> primary enters 60s cooldown.
    assert "".join(b._chat_stream([{"role": "user", "content": "one"}], own_browser=False, model=b.CLOUD_MODEL)) == "Ok."
    assert asked == ["gemini-2.5-flash", "gemini-3.5-flash-lite"]

    # Second turn during cooldown: goes straight to spare.
    now[0] += 30.0
    assert "".join(b._chat_stream([{"role": "user", "content": "two"}], own_browser=False, model=b.CLOUD_MODEL)) == "Ok."
    assert asked == ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]

    # Third turn after cooldown expires: retries primary directly.
    now[0] += 35.0
    assert "".join(b._chat_stream([{"role": "user", "content": "three"}], own_browser=False, model=b.CLOUD_MODEL)) == "Ok."
    assert asked == ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash"]
    shared.close()


def test_instant_greeting_fast_path_is_strictly_anchored(monkeypatch):
    monkeypatch.setattr(b.persona_profile, "persona_prompt", lambda: "")
    for greeting, expected in (
        ("hi", "Hello. How can I help?"),
        ("Hi!", "Hello. How can I help?"),
        ("hello", "Hello. How can I help?"),
        ("hey", "Hello. How can I help?"),
        ("hey ultron", "Hello. How can I help?"),
        ("Hello, Ultron!", "Hello. How can I help?"),
        ("good morning", "Good morning. How can I help?"),
        ("Good afternoon, Ultron", "Good afternoon. How can I help?"),
        ("good evening!", "Good evening. How can I help?"),
    ):
        assert b._instant("c", greeting) == expected, greeting

    for non_greeting in (
        "",
        "ultron",
        "yes",
        "send",
        "cancel",
        "hi can you speak gujarati?",
        "hey what is my wifi status?",
        "hello, open Safari and check my battery",
        "good morning, what's the weather in Surat?",
    ):
        assert b._instant("c", non_greeting) is None, non_greeting
