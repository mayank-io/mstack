"""Tests for the _browse.py expression builder.

These do NOT drive a real browser. They pin how a Playwright-shaped call is
translated into the single expression `$B js` accepts — which is where the
adapter can go silently wrong.

Regression origin: evaluate() accepted *args and discarded them. A caller
written in Playwright idiom, page.evaluate(fn, {focalId, handle}), saw both as
undefined. In x-post that meant the thread-root walk reported "not a thread"
for a real thread, with no error raised anywhere.
"""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _browse  # noqa: E402


class Spy(_browse.BrowsePage):
    """Captures the expression instead of shelling out to $B."""

    def __init__(self, reply="null"):
        self.sent = None
        self.reply = reply

    def _run(self, *args, **kwargs):
        self.sent = args[1] if len(args) > 1 else None
        return self.reply

    def _parse(self, raw):
        return raw


def ev(expr, *args, reply="null"):
    page = Spy(reply)
    result = asyncio.run(page.evaluate(expr, *args))
    return page.sent, result


# ---------------------------------------------------------------- invocation

def test_function_literal_is_invoked():
    sent, _ = ev("() => 1 + 1")
    assert "(() => 1 + 1)()" in sent


def test_bare_expression_is_not_invoked():
    sent, _ = ev("document.title")
    assert "()" not in sent.replace("JSON.stringify((document.title))", "")


def test_result_is_stringified():
    """$B js prints its result, so an object would arrive as [object Object]."""
    sent, _ = ev("() => ({a: 1})")
    assert sent.startswith("JSON.stringify(")


def test_already_stringified_not_double_wrapped():
    sent, _ = ev("JSON.stringify({a: 1})")
    assert sent.count("JSON.stringify") == 1


# ---------------------------------------------------------------- arguments

def test_arguments_are_passed_not_dropped():
    """THE regression. Args must reach the function."""
    sent, _ = ev("({focalId, handle}) => focalId", {"focalId": "123", "handle": "abc"})
    assert "123" in sent and "abc" in sent
    assert "JSON.parse" in sent


def test_multiple_arguments_applied_in_order():
    sent, _ = ev("(a, b) => a + b", 1, 2)
    payload = json.loads(json.loads(sent[sent.index("JSON.parse(") + len("JSON.parse("):
                                        sent.rindex(")))")].strip().rstrip(")")))
    assert payload == [1, 2]


def test_arguments_are_json_escaped():
    """A quote or backslash in an argument must not break out of the expression."""
    sent, _ = ev("(s) => s", 'he said "hi" \\ bye')
    # The payload survives a full round trip rather than terminating the string.
    assert sent.count("JSON.parse") == 1


def test_arguments_on_non_function_is_an_error():
    """Silently ignoring them is what caused the original bug."""
    with pytest.raises(_browse.BrowseError, match="not a function"):
        ev("document.title", {"a": 1})


# ---------------------------------------------------------------- decoding

def test_json_string_reply_is_decoded():
    _, result = ev("() => ({a: 1})", reply='{"a": 1}')
    assert result == {"a": 1}


def test_non_json_reply_passes_through():
    _, result = ev("() => 'plain'", reply="not json at all")
    assert result == "not json at all"


# ---------------------------------------------------------------- idiom parity

def test_wait_for_timeout_exists():
    """Present so Playwright-idiom callers need no rewrite; absence of this
    method previously raised AttributeError mid-extraction."""
    page = Spy()
    asyncio.run(page.wait_for_timeout(1))


# ---------------------------------------------------------------- async

def test_async_function_is_refused_loudly():
    """`$B js` does not await promises — verified live against gstack: an async
    IIFE with a real 300ms await prints nothing, and JSON.stringify of the
    pending promise gives "{}". There is no expression-level fix, so the
    adapter must fail rather than hand back an empty result that reads as
    success. blog-post's async scroll returned "no images found" this way."""
    with pytest.raises(_browse.BrowseError, match="cannot run async"):
        ev("async () => ({ok: 42})")


def test_expression_containing_await_is_refused():
    with pytest.raises(_browse.BrowseError, match="cannot run async"):
        ev("() => { const x = await go(); return x; }")


def test_refusal_names_the_workaround():
    """An error that does not say what to do instead just moves the confusion."""
    with pytest.raises(_browse.BrowseError, match="wait_for_timeout"):
        ev("async () => 1")


def test_sync_function_still_works():
    sent, _ = ev("() => ({ok: 1})")
    assert sent.startswith("JSON.stringify((")
    assert "async" not in sent


# ---------------------------------------------------------------- lifecycle

class LifecycleSpy(_browse.BrowsePage):
    """Records browse subcommands; simulates an existing-daemon refusal."""

    def __init__(self, daemon_running=False):
        self.calls = []
        self.daemon_running = daemon_running

    def _run(self, *args, **kwargs):
        self.calls.append(args[0])
        if args[0] == "status":
            return "Status: healthy\nMode: headed\nTabs: 1\n"
        if args[0] == "connect" and self.daemon_running and "--force-restart" not in args:
            raise _browse.BrowseError(
                "`browse connect` failed: [browse] A healthy daemon is already "
                "running (PID 21831, launched mode)."
            )
        return ""


def test_connect_tolerates_an_existing_daemon():
    """The user's normal state is a headed daemon already holding their logins.
    Treating that refusal as fatal would fail every fetch skill at step one."""
    p = LifecycleSpy(daemon_running=True)
    p.connect()
    assert p._owns_daemon is False


def test_connect_starts_one_when_none_running():
    p = LifecycleSpy(daemon_running=False)
    p.connect()
    assert p._owns_daemon is True


def test_close_never_disconnects():
    """close() is a no-op by design. It killed the user's session three ways
    before: disconnecting a daemon we only attached to, disconnecting one we
    had just force-restarted into headed (so the fix undid itself between
    calls), and six skills instructing it in prose."""
    for running in (True, False):
        p = LifecycleSpy(daemon_running=running)
        p.connect()
        p.calls.clear()
        p.close()
        assert "disconnect" not in p.calls


def test_explicit_disconnect_still_available():
    p = LifecycleSpy(daemon_running=True)
    p.connect()
    p.calls.clear()
    p.disconnect_explicitly()
    assert "disconnect" in p.calls


def test_connect_reraises_unrelated_failures():
    class Boom(LifecycleSpy):
        def _run(self, *a, **k):
            raise _browse.BrowseError("browse binary not found")
    with pytest.raises(_browse.BrowseError, match="not found"):
        Boom().connect()


# ---------------------------------------------------------------- wait

class WaitSpy(_browse.BrowsePage):
    def __init__(self, err=None):
        self.err = err
        self.calls = []

    def _run(self, *args, **kwargs):
        self.calls.append(args)
        if self.err:
            raise _browse.BrowseError(self.err)
        return ""


def test_wait_accepts_multiple_matches():
    """`$B wait` refuses a non-unique selector; Playwright waits for the first
    match. wait_for_selector("article") is how every X capture starts, and an X
    status page always has several — so this rejected every real post."""
    p = WaitSpy("`browse wait` failed: Selector matched multiple elements. "
                "Be more specific or use @refs from 'snapshot'.")
    asyncio.run(p.wait_for_selector("article"))  # must not raise


def test_wait_still_raises_when_absent():
    p = WaitSpy("`browse wait` failed: Timeout 20000ms exceeded")
    with pytest.raises(_browse.BrowseError, match="never appeared"):
        asyncio.run(p.wait_for_selector("nope"))


def test_wait_passes_through_when_unique():
    p = WaitSpy()
    asyncio.run(p.wait_for_selector("article"))
    assert p.calls[0][0] == "wait"


# ---------------------------------------------------------------- headed mode

class ModeSpy(_browse.BrowsePage):
    """Simulates a daemon reporting a given mode, flipping after force-restart."""

    def __init__(self, mode="headed", mode_after_restart=None, already_running=False):
        self.calls = []
        self._mode = mode
        self._after = mode_after_restart or mode
        self.already_running = already_running

    def _run(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "connect":
            if "--force-restart" in args:
                self._mode = self._after
                return ""
            if self.already_running:
                raise _browse.BrowseError("A healthy daemon is already running (PID 1).")
            return ""
        if args[0] == "status":
            return f"Status: healthy\nMode: {self._mode}\nTabs: 1\n"
        return ""


def test_headed_daemon_is_left_alone():
    p = ModeSpy(mode="headed", already_running=True)
    p.connect()
    assert not any("--force-restart" in c for c in p.calls)


def test_launched_daemon_is_force_restarted():
    """THE one that keeps biting. A daemon that dies and restarts comes back
    'launched' — gstack's own Chromium on a fresh profile, logged into
    nothing — and every gated page then returns an authwall that reads as a
    short page. connect() does not report which mode you got."""
    p = ModeSpy(mode="launched", mode_after_restart="headed")
    p.connect()
    assert any("--force-restart" in c for c in p.calls)
    assert p.mode() == "headed"


def test_refuses_when_headed_is_unreachable():
    """Better to stop than to capture logged-out content that looks fine."""
    p = ModeSpy(mode="launched", mode_after_restart="launched")
    with pytest.raises(_browse.BrowseError, match="not 'headed'"):
        p.connect()


def test_require_headed_false_skips_the_check():
    p = ModeSpy(mode="launched")
    p.connect(require_headed=False)
    assert not any("--force-restart" in c for c in p.calls)


def test_mode_parses_status_output():
    assert ModeSpy(mode="headed").mode() == "headed"
    assert ModeSpy(mode="launched").mode() == "launched"


# ---------------------------------------------------------------- cookies

class CookieSpy(_browse.BrowsePage):
    """Returns canned `$B cookies` stdout without shelling out."""

    def __init__(self, out):
        self.out = out

    def _run(self, *args, **kwargs):
        assert args[0] == "cookies"
        return self.out


_JAR = """[
  {
    "name": "SID",
    "value": "abc",
    "domain": ".youtube.com"
  }
]
"""


def test_cookies_parses_pretty_printed_json():
    """`$B cookies` pretty-prints across many lines. The last-line parse used
    everywhere else in this adapter sees a bare `]` — i.e. "no cookies" — which
    would hand yt-dlp an empty jar and 403 every member-only download."""
    assert _browse.BrowsePage.cookies(CookieSpy(_JAR)) == [
        {"name": "SID", "value": "abc", "domain": ".youtube.com"}
    ]


def test_cookies_skips_browse_progress_chatter():
    """`[browse] Starting server...` also begins with `[`, so a naive scan for
    the first `[` would try to JSON-decode the log line."""
    out = "[browse] Starting server...\n" + _JAR
    assert len(_browse.BrowsePage.cookies(CookieSpy(out))) == 1


def test_cookies_returns_empty_list_when_there_are_none():
    assert _browse.BrowsePage.cookies(CookieSpy("[]\n")) == []
    assert _browse.BrowsePage.cookies(CookieSpy("")) == []


# ------------------------------------------------------------- sync façade

class SyncSpy(_browse.BrowsePage):
    """Records every `$B` subcommand instead of running one."""

    def __init__(self, reply="null"):
        self.calls = []
        self.reply = reply

    def _run(self, *args, **kwargs):
        self.calls.append(args)
        return self.reply


def test_sync_evaluate_returns_a_value_not_a_coroutine():
    """x_extract/xpost_download are written against the sync API: they use the
    return value directly. A coroutine there is never awaited, and every
    extraction comes back empty with no error anywhere."""
    page = _browse.SyncBrowsePage(SyncSpy(reply='"object"'))
    assert page.evaluate("typeof window.__xExtract") == "object"


def test_sync_evaluate_applies_arguments():
    spy = SyncSpy()
    _browse.SyncBrowsePage(spy).evaluate("(h) => f(h)", "bourboncap")
    assert "bourboncap" in spy.calls[-1][1]


def test_sync_url_reads_the_live_location():
    """xpost_download derives the focal status id from `page.url`."""
    spy = SyncSpy(reply="https://x.com/bob/status/1\n")
    assert _browse.SyncBrowsePage(spy).url == "https://x.com/bob/status/1"
    assert spy.calls[-1][0] == "url"


def test_sync_goto_and_wait_reach_the_same_browse_binary():
    spy = SyncSpy()
    page = _browse.SyncBrowsePage(spy)
    page.goto("https://x.com/bob/status/1")
    page.wait_for_selector("article", timeout=15000)
    assert [c[0] for c in spy.calls] == ["goto", "wait"]


def test_sync_wait_for_selector_tolerates_multiple_matches():
    """An X status page always has several <article> elements; Playwright waits
    for the first and does not care how many there are."""
    class Multi(SyncSpy):
        def _run(self, *args, **kwargs):
            self.calls.append(args)
            raise _browse.BrowseError("Selector matched multiple elements")

    _browse.SyncBrowsePage(Multi()).wait_for_selector("article")


def test_sync_session_never_tears_down_the_daemon():
    """The daemon holds the user's logins; it is not this object's to close."""
    session = _browse.sync_browse_page()
    session._page = SyncSpy()
    session._page.connect = lambda **_: None
    page = session.__enter__()
    assert isinstance(page, _browse.SyncBrowsePage)
    session.__exit__(None, None, None)
    assert not any(c[0] == "disconnect" for c in session._page.calls)


# ---------------------------------------------------------------- tabs

class TabSpy(_browse.BrowsePage):
    """Returns canned replies per `$B` subcommand and records every call."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def _run(self, *args, **kwargs):
        self.calls.append(args)
        return self.replies.get(args[0], "")


def test_new_tab_returns_the_tab_id():
    """The iterator closes each post's tab by id; a wrong id closes the user's
    profile tab instead."""
    spy = TabSpy({"newtab": '{"tabId":7,"url":"https://x.com/a/status/1"}\n'})
    assert spy.new_tab("https://x.com/a/status/1") == 7
    assert spy.calls == [("newtab", "https://x.com/a/status/1", "--json")]


def test_new_tab_tolerates_browse_progress_chatter():
    spy = TabSpy({"newtab": '[browse] Starting server...\n{"tabId":3,"url":null}\n'})
    assert spy.new_tab("https://x.com/") == 3


def test_new_tab_without_an_id_raises():
    """No id means no way to close the tab again — refuse rather than leak it."""
    with pytest.raises(_browse.BrowseError, match="tab id"):
        TabSpy({"newtab": "Opened tab 3\n"}).new_tab("https://x.com/")
    with pytest.raises(_browse.BrowseError, match="tab id"):
        TabSpy({"newtab": '{"tabId":"3"}\n'}).new_tab("https://x.com/")


def test_new_tab_requires_a_url():
    with pytest.raises(ValueError):
        TabSpy().new_tab("")


_TABS = (
    "  [1] Home / X — https://x.com/home\n"
    "→ [4] bob (@bob) / X — https://x.com/bob\n"
    "  [5] (untitled) — about:blank\n"
)


def test_active_tab_parses_the_arrow_line():
    assert TabSpy({"tabs": _TABS}).active_tab() == 4


def test_active_tab_raises_when_none_is_marked():
    """Guessing a tab would switch the user's view somewhere arbitrary."""
    with pytest.raises(_browse.BrowseError, match="active tab"):
        TabSpy({"tabs": _TABS.replace("→", " ")}).active_tab()
    with pytest.raises(_browse.BrowseError, match="active tab"):
        TabSpy({"tabs": ""}).active_tab()


def test_switch_and_close_pass_the_id():
    spy = TabSpy()
    spy.switch_tab(4)
    spy.close_tab(7)
    assert spy.calls == [("tab", "4"), ("closetab", "7")]


@pytest.mark.parametrize("bad", [None, "7", 7.0, True])
def test_close_tab_refuses_anything_but_an_int(bad):
    """`$B closetab` with no id closes the ACTIVE tab — possibly the user's own.
    Never let a missing id reach it."""
    spy = TabSpy()
    with pytest.raises(TypeError):
        spy.close_tab(bad)
    assert spy.calls == []


@pytest.mark.parametrize("bad", [None, "4", True])
def test_switch_tab_refuses_anything_but_an_int(bad):
    spy = TabSpy()
    with pytest.raises(TypeError):
        spy.switch_tab(bad)
    assert spy.calls == []


def test_sync_facade_exposes_the_tab_surface():
    spy = TabSpy({"newtab": '{"tabId":9}\n', "tabs": _TABS})
    page = _browse.SyncBrowsePage(spy)
    assert page.active_tab() == 4
    assert page.new_tab("https://x.com/a/status/1") == 9
    page.switch_tab(4)
    page.close_tab(9)
    assert [c[0] for c in spy.calls] == ["tabs", "newtab", "tab", "closetab"]


# ---------------------------------------------------------------- capture mode (PP_CAPTURE=1)

class CaptureSpy(_browse.BrowsePage):
    """Records every browse call; simulates a daemon in a given mode, tab ids, the url sequence and the js reply."""

    def __init__(self, mode="headed", urls=None, daemon=True, newtab_reply='{"tabId": 7}', js_reply='"ok"', closetab_error=None):
        self.calls = []
        self._mode = mode
        self._urls = list(urls or [])
        self._daemon = daemon
        self._newtab_reply = newtab_reply
        self._js_reply = js_reply
        self._closetab_error = closetab_error
        self._b = "browse"
        self._name = ""   # the fake tab's window.name
        self._open = set()   # tab ids the fake daemon still has
        self._redirects = {}   # requested url -> where the fake server sends it
        self._tab, self._landed, self._own_tabs, self._token = None, None, frozenset(), None

    def _cur_url(self):
        return self._urls.pop(0) if len(self._urls) > 1 else (self._urls[0] if self._urls else "")

    def _run(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "tabs":
            return "".join(f"→ [{i}] https://somewhere.example/\n" for i in sorted(self._open))
        if args[0] == "closetab":
            self._open.discard(int(args[1]))
        if args[0] == "status":
            if self._daemon == "hang":
                raise subprocess.TimeoutExpired(cmd="browse status", timeout=60)
            if not self._daemon:
                raise _browse.BrowseError("`browse status` failed: no daemon running (BROWSE_NO_AUTOSTART)")
            return f"Status: healthy\nMode: {self._mode}\nTabs: 1\n"
        if args[0] == "newtab":
            try:
                self._open.add(json.loads(self._newtab_reply)["tabId"])
                self._name = ""   # a fresh tab
            except (ValueError, KeyError, TypeError):
                pass
            return self._newtab_reply
        if args[0] == "url":
            return self._cur_url()
        if args[0] == "js":
            expr = args[1]
            if expr == "window.name":
                return json.dumps(self._name)
            if expr.startswith("(window.name === '' && "):   # the adapter marks a blank-named tab on the landed host
                if self._name == "":
                    self._name = json.loads(expr.split("? (window.name = ")[1].split(", 1)")[0])
                    return "1"
                return "0"
            if expr.startswith("(window.name === ") and "location.assign(" in expr:   # a guarded navigation
                token = json.loads(expr[len("(window.name === "):].split(" ? ")[0])
                if self._name != token:
                    return "0"
                target = json.loads(expr.split("location.assign(")[1].split("), 1)")[0])
                self._urls = [self._redirects.get(target, target)]
                return "1"
            if expr.startswith("(window.name === ") and "location.href" in expr:   # a guarded url read
                token = json.loads(expr[len("(window.name === "):].split(" ? ")[0])
                return json.dumps(self._cur_url()) if self._name == token else json.dumps(_browse.HOST_MISMATCH)
            return self._js_reply
        if args[0] == "closetab" and self._closetab_error:
            raise _browse.BrowseError(self._closetab_error)
        return ""


def _pinned(calls, name):
    return [c for c in calls if c[0] == name]


@pytest.fixture
def capture(monkeypatch, tmp_path):
    monkeypatch.setenv("PP_CAPTURE", "1")
    monkeypatch.setenv("BROWSE_STATE_FILE", str(tmp_path / "no-daemon.json"))   # no daemon state on the test host
    monkeypatch.setattr(_browse.time, "sleep", lambda s: None)


def test_capture_mode_reads_the_env(monkeypatch):
    for v, want in (("1", True), ("yes", True), ("0", False), ("", False)):
        monkeypatch.setenv("PP_CAPTURE", v)
        assert _browse.capture_mode() is want
    monkeypatch.delenv("PP_CAPTURE")
    assert _browse.capture_mode() is False


def test_host_normalisation():
    h = _browse._host
    assert h("https://www.X.com/a") == "x.com" and h("https://x.com./a") == "x.com" and h("https://x.com:8443/a") == "x.com:8443"
    assert h("https://bücher.example/") == "xn--bcher-kva.example"
    assert h("about:blank") == "" and h("data:text/html,hi") == "" and h("file:///etc/passwd") == "" and h("") == ""
    assert h("chrome://settings/") == "" and h("file://localhost/etc/passwd") == "" and h("javascript://x.com/%0aalert(1)") == ""
    assert h("https://example.com:443/a") == "example.com" and h("http://example.com:80/a") == "example.com" and h("http://example.com:443/") == "example.com:443"
    assert h("http://[::1]:8080/a") == "[::1]:8080" and h("https://example.com:abc/") == "" and h("https://example.com:99999/") == ""


def test_capture_run_sets_no_autostart_and_pins_the_tab(capture, monkeypatch):
    seen = []

    def fake_run(argv, **kw):
        seen.append((argv, kw.get("env")))
        class P: returncode, stdout, stderr = 0, "", ""
        return P()

    monkeypatch.setattr(_browse.subprocess, "run", fake_run)
    p = _browse.BrowsePage.__new__(_browse.BrowsePage)
    p._b, p._quiet, p._tab, p._landed, p._own_tabs = "browse", False, None, None, frozenset()
    p._run("status")
    assert seen[0][1]["BROWSE_NO_AUTOSTART"] == "1"
    with pytest.raises(_browse.BrowseError, match="no page open"):
        p._pinned("js", "1")   # a read before the first goto never reaches the browser
    p._tab = 7
    p._pinned("js", "1")
    assert seen[1][0][-3:] == ["1", "--tab-id", "7"]
    monkeypatch.delenv("PP_CAPTURE")
    p._run("status")
    assert seen[2][1] is None   # outside capture mode the environment is untouched


def test_capture_connect_never_starts_or_restarts(capture):
    p = CaptureSpy(mode="headed")
    p.connect()
    assert [c[0] for c in p.calls] == ["status"] and p._owns_daemon is False


def test_capture_connect_exits_6_when_not_headed_absent_or_hung(capture):
    for spy in (CaptureSpy(mode="launched"), CaptureSpy(daemon=False), CaptureSpy(daemon="hang")):
        with pytest.raises(_browse.BrowseUnavailable):
            spy.connect()
        assert not any(c[0] == "connect" for c in spy.calls)
        with pytest.raises(SystemExit) as e:
            _browse._connect_or_exit(spy)
        assert e.value.code == 6


def test_capture_exit_6_through_the_context_managers(capture, monkeypatch):
    real_page = _browse.BrowsePage
    monkeypatch.setattr(_browse, "BrowsePage", lambda quiet=False: CaptureSpy(mode="launched"))

    async def go():
        async with _browse.browse_page():
            pass

    with pytest.raises(SystemExit) as e:
        asyncio.run(go())
    assert e.value.code == 6
    with pytest.raises(SystemExit) as e:
        with _browse.sync_browse_page():
            pass
    assert e.value.code == 6
    monkeypatch.setattr(_browse, "_resolve_browse", lambda: (_ for _ in ()).throw(RuntimeError("gstack browser not found")))
    monkeypatch.setattr(_browse, "BrowsePage", real_page)
    with pytest.raises(SystemExit) as e:
        _browse.sync_browse_page()
    assert e.value.code == 6


def test_outside_capture_mode_a_missing_binary_still_raises(monkeypatch):
    monkeypatch.setattr(_browse, "_resolve_browse", lambda: (_ for _ in ()).throw(RuntimeError("gstack browser not found")))
    with pytest.raises(RuntimeError, match="not found"):
        _browse.sync_browse_page()


def test_capture_works_in_its_own_tab_and_closes_it(capture):
    p = CaptureSpy(urls=["https://x.com/u/status/1"])
    p.connect()
    p.goto_sync("https://x.com/u/status/1")
    assert p._tab == 7 and p._landed == "x.com" and p.active_tab() == 7
    assert _pinned(p.calls, "newtab")[0] == ("newtab", "--json")   # the tab is owned before anything can fail
    assert _pinned(p.calls, "goto")[0] == ("goto", "https://x.com/u/status/1", "--tab-id", "7")
    assert p._token and p._name == p._token   # the tab carries this page's token in window.name
    assert p.evaluate_sync("() => 1") == "ok"
    asyncio.run(p.wait_for_selector("article"))
    p.goto_sync("https://x.com/u/status/2")   # a second goto stays in the same tab
    p.close()
    names = [c[0] for c in p.calls]
    assert names.count("newtab") == 1 and names.count("closetab") == 1 and "tab" not in names   # `tabs` is read only to prove its own tab exists
    for c in p.calls:   # every command after newtab is pinned to the tab
        if c[0] in ("js", "wait", "url", "goto", "closetab"):
            assert c[-2:] == ("--tab-id", "7"), c
    assert p._tab is None and p._own_tabs == frozenset()


def test_capture_sync_wrapper_opens_and_closes_the_tab(capture, monkeypatch):
    spy = CaptureSpy(urls=["https://x.com/a"])
    monkeypatch.setattr(_browse, "BrowsePage", lambda quiet=False: spy)
    with _browse.sync_browse_page() as page:
        page.goto("https://x.com/a")
        assert page.evaluate("() => 1") == "ok" and page.url == "https://x.com/a"
    names = [c[0] for c in spy.calls]
    assert names.index("newtab") < names.index("js") < names.index("closetab") and spy._tab is None


def test_capture_evaluate_carries_the_host_check_in_the_expression(capture):
    p = CaptureSpy(urls=["https://www.youtube.com/watch?v=1"])
    p.connect()
    p.goto_sync("https://youtu.be/1")
    assert p._landed == "youtube.com"
    p.evaluate_sync("() => document.title")
    expr = [c for c in _pinned(p.calls, "js") if c[1].startswith("((window.name")][-1][1]
    assert f'((window.name === {json.dumps(p._token)} && ' in expr and '=== "youtube.com") ? (' in expr and "__PP_HOST_MISMATCH__" in expr
    for reply in ('"__PP_HOST_MISMATCH__"', "__PP_HOST_MISMATCH__"):   # the tab or host changed in the browser itself
        p._js_reply = reply
        with pytest.raises(_browse.BrowseError, match="gone or left youtube.com"):
            p.evaluate_sync("() => 1")


def test_capture_refuses_to_read_after_the_page_left_its_host(capture):
    p = CaptureSpy(urls=["https://x.com/u/status/1", "https://x.com/u/status/1", "https://evil.example/phish"])
    p.connect()
    p.goto_sync("https://t.co/abc")   # a redirect at goto is fine: the landed host is where it settled
    assert p._landed == "x.com"
    with pytest.raises(_browse.BrowseError, match="moved from x.com to evil.example"):
        asyncio.run(p.wait_for_selector("article"))
    assert not _pinned(p.calls, "wait")[1:]   # refused before the read; the one wait is the settle
    p._urls = [""]   # about:blank, data: and a daemon that prints nothing all fail closed
    with pytest.raises(_browse.BrowseError, match="an unnamed page"):
        asyncio.run(p.wait_for_selector("article"))


def test_capture_settles_a_redirect_before_recording_the_host(capture):
    p = CaptureSpy(urls=["https://t.co/abc", "https://x.com/u/status/1", "https://x.com/u/status/1"])   # the shortener page, then where it sent us
    p.connect()
    p.goto_sync("https://t.co/abc")
    assert p._landed == "x.com"
    assert _pinned(p.calls, "wait")[0][1] == "--networkidle"


def test_capture_refuses_a_later_goto_to_another_host(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    p.goto_sync("https://x.com/a")
    with pytest.raises(_browse.BrowseError, match="refusing to leave x.com for evil.example"):
        p.goto_sync("https://evil.example/b")
    assert len(_pinned(p.calls, "goto")) == 1 and p._landed == "x.com"
    p.goto_sync("https://www.x.com/b")   # www. is the same host; a later goto is a token-guarded location.assign
    assert len(_pinned(p.calls, "goto")) == 1
    assert any("location.assign(\"https://www.x.com/b\")" in c[1] for c in _pinned(p.calls, "js")) and p.current_url() == "https://www.x.com/b"


def test_capture_refuses_reads_before_the_first_goto(capture):
    p = CaptureSpy(urls=["https://user.example/inbox"])
    p.connect()
    for call in (lambda: p.evaluate_sync("() => 1"), lambda: asyncio.run(p.wait_for_selector("a")), p.active_tab, p.current_url):
        with pytest.raises(_browse.BrowseError, match="no page open"):
            call()
    assert not any(c[0] in ("js", "wait", "tabs", "url") for c in p.calls)
    p._newtab_reply = "nonsense"
    with pytest.raises(_browse.BrowseError, match="no tab id"):
        p.goto_sync("https://x.com/a")
    with pytest.raises(_browse.BrowseError, match="no page open"):   # a failed newtab leaves the page closed
        p.evaluate_sync("() => 1")


def test_capture_never_touches_the_users_tabs(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    p.goto_sync("https://x.com/a")
    for call in (lambda: p.switch_tab(3), lambda: p.close_tab(3)):
        with pytest.raises(_browse.BrowseError, match="not one this page opened"):
            call()
    assert not any(c[0] in ("tab", "closetab") for c in p.calls)
    with pytest.raises(_browse.BrowseError, match="one tab"):   # a second tab would never be read
        p.new_tab()
    with pytest.raises(_browse.BrowseError, match="one tab"):
        p.new_tab("https://x.com/b")
    p.switch_tab(7)   # its own tab: already pinned, so no `tab 7` that would move the user's focus
    assert not any(c[0] == "tab" for c in p.calls)
    with pytest.raises(_browse.BrowseError, match="capture mode"):
        p.cookies()
    assert not any(c[0] == "cookies" for c in p.calls)
    p.close_tab(7)
    assert ("closetab", "7", "--tab-id", "7") in p.calls and p._tab is None and p._own_tabs == frozenset()
    assert p._landed == "x.com"   # closing the tab does not lift the host lock
    with pytest.raises(_browse.BrowseError, match="refusing to leave x.com"):
        p.goto_sync("https://evil.example/b")
    p._newtab_reply = '{"tabId": 9}'
    p.goto_sync("https://x.com/c")   # a reopened tab keeps the host
    assert p._tab == 9 and p._landed == "x.com" and p._token


def test_capture_detects_a_tab_the_user_closed(capture):
    """gstack only warns when --tab-id names a closed tab and runs the command on the active one, the user's."""
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    p.goto_sync("https://x.com/a")
    p._name = ""   # the pinned command now reaches a tab without this page's token
    for call in (lambda: asyncio.run(p.wait_for_selector("article")), lambda: p.goto_sync("https://x.com/b")):
        with pytest.raises(_browse.BrowseError, match="capture tab is gone"):
            call()
    assert len(_pinned(p.calls, "goto")) == 1 and len(_pinned(p.calls, "wait")) == 1   # only the first goto and the settle


def test_capture_visits_http_pages_only(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    for url in ("file:///etc/passwd", "chrome://settings/", "data:text/html,<h1>x</h1>", "about:blank"):
        with pytest.raises(_browse.BrowseError, match="http\\(s\\) pages only"):
            p.goto_sync(url)
    assert not any(c[0] in ("newtab", "goto") for c in p.calls)
    p._urls = ["about:blank"]   # the navigation settles on an unnamed page
    with pytest.raises(_browse.BrowseError, match="unnamed or non-http"):
        p.goto_sync("https://x.com/a")
    assert p._landed is None and p._token is None and p._name == ""
    with pytest.raises(_browse.BrowseError, match="not available in capture mode"):
        p.disconnect_explicitly()
    assert not any(c[0] == "disconnect" for c in p.calls)
    assert "location.protocol" in _browse._HOST_JS
    assert p._token is None
    p2 = CaptureSpy(urls=["https://x.com/a"]); p2.connect(); p2.goto_sync("https://x.com/a")
    assert p2._token.startswith("pp-")   # never a bare number that `$B js` would print unquoted


def test_capture_later_goto_checks_where_it_landed(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p._redirects["https://x.com/redirect-to-evil"] = "https://evil.example/secret"
    p.connect()
    p.goto_sync("https://x.com/a")
    with pytest.raises(_browse.BrowseError, match="moved from x.com to evil.example"):
        p.goto_sync("https://x.com/redirect-to-evil")   # a 302 off the host fails at the goto, not at the next read


def test_capture_new_tab_then_goto_is_still_one_tab(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    assert p.new_tab() == 7 and p._tab == 7
    with pytest.raises(_browse.BrowseError, match="one tab"):
        p.new_tab()
    p.goto_sync("https://x.com/a")
    assert len(_pinned(p.calls, "newtab")) == 1 and p._token


def test_outside_capture_mode_the_sentinel_is_just_a_string():
    p = CaptureSpy(js_reply=json.dumps(_browse.HOST_MISMATCH))
    p.connect()
    assert p.evaluate_sync("() => 1") == _browse.HOST_MISMATCH


def test_capture_detects_a_tab_closed_before_it_was_marked(capture):
    """The tab vanishes while the first navigation settles: gstack would run every pinned command on the user's active tab,
    so the host must not be recorded from it and no token may be written into it."""
    class Vanishes(CaptureSpy):
        def _run(self, *args, **kwargs):
            out = super()._run(*args, **kwargs)
            if args[0] == "goto":
                self._open.discard(7)
            return out

    p = Vanishes(urls=["https://mail.example/inbox"])
    p.connect()
    with pytest.raises(_browse.BrowseError, match="capture tab is gone"):
        p.goto_sync("https://x.com/a")
    assert p._landed is None and p._token is None and p._name == ""
    assert not any(c[0] == "js" for c in p.calls)   # nothing was read from or written into the user's tab


def test_capture_url_reads_are_token_guarded(capture):
    p = CaptureSpy(urls=["https://x.com/a"])
    p.connect()
    p.goto_sync("https://x.com/a")
    assert p.current_url() == "https://x.com/a"
    assert [c for c in _pinned(p.calls, "url")]   # only the settle used `url`, before the token existed
    assert all(c[0] != "url" for c in p.calls[p.calls.index(next(c for c in p.calls if c[0] == "js" and "window.name = " in c[1])):])
    p._name = ""   # the tab is gone; the pinned read lands on the user's tab
    with pytest.raises(_browse.BrowseError, match="capture tab is gone"):
        p.current_url()


def test_capture_version_check_runs_on_every_call(capture, monkeypatch, tmp_path):
    (tmp_path / "state").mkdir(); (tmp_path / "bin").mkdir()
    (tmp_path / "state" / "browse.json").write_text(json.dumps({"binaryVersion": "aaaa1111"}))
    (tmp_path / "bin" / ".version").write_text("aaaa1111\n")
    (tmp_path / "bin" / "browse").write_text("")
    monkeypatch.setenv("BROWSE_STATE_FILE", str(tmp_path / "state" / "browse.json"))
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        class P: returncode, stdout, stderr = 0, "", ""
        return P()

    monkeypatch.setattr(_browse.subprocess, "run", fake_run)
    p = _browse.BrowsePage.__new__(_browse.BrowsePage)
    p._b, p._quiet, p._tab, p._landed, p._own_tabs, p._token = str(tmp_path / "bin" / "browse"), False, 7, "x.com", frozenset({7}), "t"
    p._run("url", "--tab-id", "7")
    (tmp_path / "bin" / ".version").write_text("bbbb2222\n")   # gstack upgraded mid-run
    with pytest.raises(_browse.BrowseUnavailable, match="would restart"):
        p._run("url", "--tab-id", "7")
    assert len(calls) == 1   # the second command never reached gstack


def test_capture_refuses_when_the_gstack_binary_was_updated(capture, monkeypatch, tmp_path):
    (tmp_path / "state").mkdir(); (tmp_path / "bin").mkdir()
    (tmp_path / "state" / "browse.json").write_text(json.dumps({"binaryVersion": "aaaa1111", "mode": "headed"}))
    (tmp_path / "bin" / ".version").write_text("bbbb2222\n")
    (tmp_path / "bin" / "browse").write_text("")
    monkeypatch.setenv("BROWSE_STATE_FILE", str(tmp_path / "state" / "browse.json"))
    assert "would restart" in _browse._binary_updated(str(tmp_path / "bin" / "browse"))
    p = CaptureSpy(); p._b = str(tmp_path / "bin" / "browse")
    with pytest.raises(_browse.BrowseUnavailable, match="would restart the user's browser"):
        _browse.BrowsePage._run(p, "status")   # the real _run checks before any gstack command could trigger the restart
    (tmp_path / "bin" / ".version").write_text("aaaa1111\n")
    assert _browse._binary_updated(str(tmp_path / "bin" / "browse")) is None
    p.connect()
    monkeypatch.setenv("BROWSE_STATE_FILE", str(tmp_path / "missing.json"))
    assert _browse._binary_updated(str(tmp_path / "bin" / "browse")) is None   # no daemon state: the status check decides


def test_capture_failed_first_navigation_leaves_no_orphan_tab(capture):
    class GotoFails(CaptureSpy):
        def _run(self, *args, **kwargs):
            if args[0] == "goto":
                self.calls.append(args)
                raise _browse.BrowseError("`browse goto` failed: net::ERR_NAME_NOT_RESOLVED")
            return super()._run(*args, **kwargs)

    p = GotoFails()
    p.connect()
    with pytest.raises(_browse.BrowseError, match="NAME_NOT_RESOLVED"):
        p.goto_sync("https://nowhere.invalid/")
    assert p._own_tabs == {7} and p._landed is None
    p.close()
    assert ("closetab", "7", "--tab-id", "7") in p.calls and p._own_tabs == frozenset()


def test_youtube_canonicalises_the_video_url_in_the_browser(monkeypatch):
    import youtube_downloader as yd
    monkeypatch.setenv("PP_CAPTURE", "1")
    seen = []

    class FakePage:
        async def goto(self, url, **kw):
            seen.append(url)

        async def wait_for_timeout(self, ms):
            pass

        async def evaluate(self, js):
            return True

    class FakeCtx:
        async def __aenter__(self):
            return FakePage()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(yd, "browse_page", lambda: FakeCtx())

    async def fake_extract(self, page, url):
        seen.append(url)
        return {"transcript": "t"}

    monkeypatch.setattr(yd.BrowserExtractor, "_extract_from_page", fake_extract)
    asyncio.run(yd.BrowserExtractor().extract("https://youtu.be/abc123xyz00?t=5", export_cookies=False))
    assert seen == ["https://www.youtube.com", "https://www.youtube.com/watch?v=abc123xyz00"]   # the capture stays on youtube.com
    monkeypatch.delenv("PP_CAPTURE")
    seen.clear()
    asyncio.run(yd.BrowserExtractor().extract("https://youtu.be/abc123xyz00?t=5", export_cookies=False))
    assert seen[1] == "https://youtu.be/abc123xyz00?t=5"   # outside capture mode the page opened is the caller's, as before


def test_capture_close_never_raises_and_closes_every_own_tab(capture, capsys):
    p = CaptureSpy(urls=["https://x.com/a"], closetab_error="`browse closetab` failed: no such tab")
    p.connect()
    p.goto_sync("https://x.com/a")
    p.close()   # must not raise, even though closetab fails
    assert [c[1] for c in _pinned(p.calls, "closetab")] == ["7"] and p._own_tabs == frozenset()
    assert "could not close tab 7" in capsys.readouterr().err

    spy2 = CaptureSpy(urls=["https://x.com/a"], closetab_error="gone")

    async def body():
        async with _browse.browse_page() as page:
            await page.goto("https://x.com/a")
            raise ValueError("the body's own error")

    import unittest.mock as um
    with um.patch.object(_browse, "BrowsePage", lambda quiet=False: spy2):
        with pytest.raises(ValueError, match="the body's own error"):   # close() never masks it
            asyncio.run(body())
    assert _pinned(spy2.calls, "closetab")   # and it did try to close the tab


def test_outside_capture_mode_nothing_changes():
    p = CaptureSpy(urls=["https://x.com/u/status/1"])
    p.connect()
    p.goto_sync("https://x.com/u/status/1")
    p.evaluate_sync("() => 1")
    asyncio.run(p.wait_for_selector("article"))
    p.goto_sync("https://evil.example/anywhere")   # no host lock outside capture mode
    p.close()
    assert [c[0] for c in p.calls] == ["connect", "status", "goto", "js", "wait", "goto"]
    assert not any("--tab-id" in c for c in p.calls)
    assert "__PP_HOST_MISMATCH__" not in _pinned(p.calls, "js")[0][1]
    assert p.active_tab.__func__ is _browse.BrowsePage.active_tab   # unchanged surface
    p.switch_tab(3)
    p.close_tab(3)   # any tab outside capture mode, as before
    assert p.calls[-2:] == [("tab", "3"), ("closetab", "3")]


def test_youtube_no_cookies_writes_no_jar(monkeypatch, tmp_path):
    import youtube_downloader as yd
    monkeypatch.setattr(yd.tempfile, "gettempdir", lambda: str(tmp_path))

    class FakePage:
        def cookies(self):
            return [{"domain": ".youtube.com", "name": "a", "value": "b"}]

    class FakeCtx:
        async def __aenter__(self):
            return FakePage()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(yd, "browse_page", lambda: FakeCtx())

    async def no_login(self, page):
        return True

    async def fake_extract(self, page, url):
        return {"transcript": "t"}

    monkeypatch.setattr(yd.BrowserExtractor, "_check_youtube_login", no_login)
    monkeypatch.setattr(yd.BrowserExtractor, "_extract_from_page", fake_extract)
    ex = yd.BrowserExtractor()
    asyncio.run(ex.extract("https://youtu.be/x", export_cookies=False))
    assert ex.cookies_file is None and not (tmp_path / "yt_cookies.txt").exists()
    asyncio.run(yd.BrowserExtractor().extract("https://youtu.be/x"))   # the default still exports for the interactive skill
    assert (tmp_path / "yt_cookies.txt").exists()


def test_youtube_main_wires_no_cookies_and_capture_mode(monkeypatch, tmp_path):
    import youtube_downloader as yd
    seen = []

    async def fake_extract(self, url, export_cookies=True):
        seen.append(export_cookies)
        return {"transcript": "hello world", "language": "en"}

    monkeypatch.setattr(yd.BrowserExtractor, "extract", fake_extract)
    monkeypatch.setattr(yd, "fetch_oembed_metadata", lambda url, vid: {"title": "T", "channel": "C"})
    monkeypatch.setattr(yd, "try_youtube_transcript_api", lambda vid: None)
    out = tmp_path / "t.json"
    for argv, env, want in ((["--no-cookies"], None, False), ([], None, True), ([], "1", False)):
        if env is None:
            monkeypatch.delenv("PP_CAPTURE", raising=False)
        else:
            monkeypatch.setenv("PP_CAPTURE", env)
        monkeypatch.setattr(sys, "argv", ["youtube_downloader.py", "https://www.youtube.com/watch?v=abc123xyz00", "--no-api", "--no-whisper-fallback", "-o", str(out), *argv])
        try:
            asyncio.run(yd.main())
        except SystemExit as e:
            assert e.code in (None, 0), e.code
        assert seen[-1] is want, (argv, env)
    assert len(seen) == 3
