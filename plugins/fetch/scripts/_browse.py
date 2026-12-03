#!/usr/bin/env python3
"""Adapter that drives the gstack browser (`$B`) behind a minimal Playwright-like API.

Why: the gstack browser holds the user's logged-in sessions. A fresh headless
Playwright instance is logged out and silently returns login walls or truncated
content that looks like a successful capture. gstack exposes no CDP socket to
attach to, so we drive its CLI instead.

Only the surface these scripts actually used is implemented: goto, tabs,
wait_for_selector, evaluate. Signatures match Playwright's so call sites barely
change.
"""

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit

# Capture mode (PP_CAPTURE=1): the adapter is driven unattended by the portfolio worker's model run inside the user's own
# session. It then never starts or restarts the daemon (exit 6 when it is not headed, so the worker files a sign-in task), works
# in a tab of its own that it closes on exit, and refuses to read once the page has left the host it landed on.
CAPTURE_EXIT = 6


HOST_MISMATCH = "__PP_HOST_MISMATCH__"


def capture_mode() -> bool:
    return os.environ.get("PP_CAPTURE", "") not in ("", "0")


def _host(url: str) -> str:
    """The host a page is on, in the form the host check compares: punycode, lowercase, no leading ``www.`` or trailing dot,
    the port kept when the URL names one. Empty for ``about:``, ``data:``, ``blob:`` and ``file:`` pages, which the check refuses."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""   # chrome:, file:, javascript:, data: and the like are never a host a capture may stay on
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if ":" in host:
        host = f"[{host}]"   # an IPv6 literal, as location.hostname spells it
    if port in (None, 80 if parts.scheme.lower() == "http" else 443):
        return host
    return f"{host}:{port}"


_HOST_JS = ('((location.protocol === "http:" || location.protocol === "https:") ? '
            '(location.hostname.replace(/^www\\./, "").replace(/\\.$/, "").toLowerCase() + (location.port ? ":" + location.port : "")) : "")')


def _state_file() -> str:
    """gstack's daemon state file for this working directory, the way its CLI resolves it (``BROWSE_STATE_FILE``, else
    ``<git root or cwd>/.gstack/browse.json``)."""
    env = os.environ.get("BROWSE_STATE_FILE")
    if env:
        return env
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        root = ""
    return os.path.join(root or os.getcwd(), ".gstack", "browse.json")


def _binary_updated(browse_bin: str) -> str | None:
    """A reason string when the gstack binary is newer than the daemon that is running. gstack's CLI then kills and
    restarts the daemon before it honours ``BROWSE_NO_AUTOSTART``, which would end the user's signed-in session; capture
    mode checks first and refuses instead."""
    try:
        state = json.load(open(_state_file()))
        running = state.get("binaryVersion")
        current = open(os.path.join(os.path.dirname(os.path.realpath(browse_bin)), ".version")).read().strip()
    except (OSError, ValueError, AttributeError):
        return None
    if running and current and running != current:
        return f"gstack binary {current[:8]} differs from the running daemon's {running[:8]}; gstack would restart the user's browser"
    return None


_CANDIDATES = [
    os.path.expanduser("~/.claude/skills/gstack/browse/dist/browse"),
    os.path.join(os.getcwd(), ".claude/skills/gstack/browse/dist/browse"),
]


def _resolve_browse() -> str:
    for c in _CANDIDATES:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    found = shutil.which("browse")
    if found:
        return found
    raise RuntimeError(
        "gstack browser not found. Expected an executable at "
        "~/.claude/skills/gstack/browse/dist/browse.\n"
        "Refusing to fall back to a headless browser: it would be logged out and "
        "would return a login wall that looks like a successful capture."
    )


class BrowseError(RuntimeError):
    pass


class BrowseUnavailable(BrowseError):
    """Capture mode: the headed daemon is not there to drive; the caller exits CAPTURE_EXIT instead of starting one."""


class BrowsePage:
    """A Playwright-ish `page`, backed by the gstack browse CLI."""

    # Capture mode state. Class defaults so a test spy that skips __init__ still has them; _own_tabs is a frozenset and is
    # reassigned, never mutated, so instances never share one.
    _tab: int | None = None            # the tab this page opened on its first goto; every later command is pinned to it
    _landed: str | None = None         # the host that first goto settled on; every read and later goto must stay on it
    _own_tabs: frozenset = frozenset()  # every tab this page opened; the only ones it may close
    _token: str | None = None          # written into the tab's window.name once it settled; proves a pinned command reached it

    def __init__(self, quiet: bool = False):
        self._b = _resolve_browse()
        self._quiet = quiet
        self._tab = None
        self._landed = None
        self._own_tabs = frozenset()
        self._token = None

    # -- plumbing ---------------------------------------------------------

    def _run(self, *args: str, timeout: int = 180) -> str:
        env = None
        if capture_mode():   # gstack must fail fast instead of starting a daemon of its own
            why = _binary_updated(self._b)   # checked on every call: an upgrade mid-run would restart the user's browser
            if why:
                raise BrowseUnavailable(f"{why} (exit {CAPTURE_EXIT})")
            env = {**os.environ, "BROWSE_NO_AUTOSTART": "1"}
        proc = subprocess.run(
            [self._b, *args], capture_output=True, text=True, timeout=timeout, env=env
        )
        if proc.returncode != 0:
            raise BrowseError(
                f"`browse {' '.join(args[:1])}` failed: "
                f"{(proc.stderr or proc.stdout).strip()[:400]}"
            )
        return proc.stdout

    def _pinned(self, *args: str, timeout: int = 180) -> str:
        """Run a browse command against this page's own tab. In capture mode the headed daemon's active tab follows the
        user's clicks, so every command after the first goto carries ``--tab-id``; outside capture mode it is a plain run."""
        if capture_mode():
            if self._tab is None:
                raise BrowseError(f"`browse {args[0]}` refused: no page open yet (capture mode reads only the tab it opened)")
            return self._run(*args, "--tab-id", str(self._tab), timeout=timeout)
        return self._run(*args, timeout=timeout)

    @staticmethod
    def _parse(out: str):
        """Take the last non-empty stdout line and JSON-decode it if possible."""
        lines = [ln for ln in out.splitlines() if ln.strip()]
        if not lines:
            return None
        last = lines[-1].strip()
        try:
            return json.loads(last)
        except (ValueError, TypeError):
            return last

    # -- lifecycle --------------------------------------------------------

    def mode(self) -> str:
        """`headed` (attached to the user's real Chrome) or `launched`
        (gstack's own browser, fresh profile, logged out of everything)."""
        try:
            out = self._run("status", timeout=60)
        except (BrowseError, subprocess.TimeoutExpired) as e:
            if capture_mode():   # with BROWSE_NO_AUTOSTART set a missing daemon is a failure, not a start; a hung one is the same
                raise BrowseUnavailable(f"gstack daemon not running or not answering: {e} (exit {CAPTURE_EXIT})")
            raise
        for line in out.splitlines():
            if line.lower().startswith("mode:"):
                return line.split(":", 1)[1].strip()
        return "unknown"

    def connect(self, require_headed: bool = True) -> None:
        """Attach to the gstack daemon in HEADED mode, starting one if needed.

        Two failure modes this guards, both of which silently produce
        logged-out captures:

        1. `browse connect` refuses when a daemon is already running ("A
           healthy daemon is already running… Connecting headed would kill
           it"). An existing daemon is what we want, so that refusal is
           success — treating it as fatal failed every fetch skill at step one.

        2. **The daemon can be in `launched` mode.** gstack then runs its own
           Chromium against a fresh profile that is logged into nothing. Every
           gated source — X, LinkedIn, members-only YouTube — returns a login
           wall or an authwall that reads as a short page. `connect` does not
           say which mode you got, and nothing downstream checks.

        Verified repeatedly on 2026-08-24: a daemon that dies and restarts
        comes back `launched`, and the next capture silently hits an authwall.
        Checking the mode is the only reliable guard — the caller cannot tell
        from the content, which is the whole problem.
        """
        if capture_mode():   # never start or restart the user's browser from an unattended run
            current = self.mode()
            if current != "headed":
                raise BrowseUnavailable(f"gstack daemon is '{current}', not 'headed'; the capture needs the user's signed-in browser (exit {CAPTURE_EXIT})")
            self._owns_daemon = False
            return
        try:
            self._run("connect", timeout=180)
            self._owns_daemon = True
        except BrowseError as e:
            if "already running" in str(e):
                self._owns_daemon = False  # someone else's — leave it alone
            else:
                raise

        if not require_headed:
            return

        current = self.mode()
        if current == "headed":
            return

        # Wrong mode. Replacing it is safe: a `launched` daemon holds a fresh
        # profile with no logins, so there is nothing to lose — which is
        # precisely why it must be replaced.
        self._run("connect", "--force-restart", timeout=180)
        self._owns_daemon = True

        current = self.mode()
        if current != "headed":
            raise BrowseError(
                f"gstack is in '{current}' mode, not 'headed', even after a "
                f"forced restart. A launched-mode daemon uses a fresh profile "
                f"with no logins, so every gated page returns a login wall that "
                f"reads as a short page rather than an error.\n\n"
                f"Cause: gstack attaches to a Chromium running with remote "
                f"debugging. If GStack Browser is not open, there is nothing to "
                f"attach to and it silently falls back to launched.\n\n"
                f"Fix: ask the user to run /open-gstack-browser (or "
                f"/connect-chrome), then retry.\n\n"
                f"Refusing to continue — a logged-out capture is worse than "
                f"none, because it looks fine."
            )

    def close(self) -> None:
        """Leave the daemon running. This is deliberately a no-op.

        The daemon is a shared, long-lived user resource holding logged-in
        sessions — it is not this object's to tear down. Three separate ways
        that went wrong before this became a no-op:

        - Disconnecting a daemon we merely attached to closed the user's
          browser and dropped their tabs, cookies and logins mid-session.
        - Disconnecting one we had just force-restarted into `headed` mode
          destroyed the very session we established to fix a `launched`
          daemon — and the next `status` call spawned a fresh `launched` one,
          so the fix silently undid itself between calls.
        - Six skills instructed `"$B" disconnect  # when done` in prose,
          reproducing the first case by hand.

        `connect` is cheap and idempotent, so there is no cost to leaving it
        up. Pass `explicit=True` only when the user asked to close the browser.

        Capture mode closes the tabs this page opened, and nothing else. A tab that is already gone (the page closed itself,
        the user closed it, the daemon died) is logged, never raised: an error here would hide the body's own exception.
        """
        for tab in sorted(self._own_tabs):
            try:
                self._run("closetab", str(tab), "--tab-id", str(tab), timeout=60)
            except (BrowseError, subprocess.TimeoutExpired) as e:
                print(f"browse: could not close tab {tab}: {e}", file=sys.stderr)
        self._tab, self._own_tabs, self._token = None, frozenset(), None
        return

    def disconnect_explicitly(self) -> None:
        """Actually tear the daemon down. Only when the user asked for it."""
        if capture_mode():
            raise BrowseError("disconnect is not available in capture mode: the daemon is the user's browser")
        try:
            self._run("disconnect", timeout=60)
        except Exception:
            pass

    # -- session state ----------------------------------------------------

    def cookies(self) -> list[dict]:
        """The live session's cookies, in Playwright's BrowserContext.cookies() shape. Refused in capture mode: the model run
        must never see the user's session.

        Playwright hangs these off the context; gstack exposes them as
        `$B cookies`. Needed because tools that cannot share the browser
        session — yt-dlp fetching member-only audio, above all — have to be
        handed a cookie jar on disk, and the only jar worth handing them is the
        headed daemon's, since that is the one that is actually logged in.

        Parsed off the whole of stdout rather than through `_parse`: `$B
        cookies` pretty-prints a multi-line JSON array, so a last-line parse
        sees a bare `]` and returns nothing, which reads as "no cookies" — the
        same silent-empty failure mode this module exists to prevent.
        """
        if capture_mode():
            raise BrowseError("cookies are not available in capture mode")
        out = self._run("cookies", timeout=60)
        lines = out.splitlines()
        for i, line in enumerate(lines):
            stripped = line.lstrip()
            # `[browse] ...` progress chatter also starts with `[`.
            if stripped.startswith("[") and not stripped.startswith("[browse"):
                try:
                    data = json.loads("\n".join(lines[i:]))
                except (ValueError, TypeError):
                    return []
                return data if isinstance(data, list) else []
        return []

    # -- Playwright-shaped surface ---------------------------------------

    def _tab_exists(self) -> bool:
        """Whether this page's tab is still open, read from ``$B tabs`` and never returned or printed: the listing names
        every tab the user has open."""
        import re
        out = self._run("tabs", timeout=60)
        return any(re.match(rf"^\s*(?:→\s*)?\[{self._tab}\]", ln) for ln in out.splitlines())

    def _assert_tab(self) -> None:
        """Capture mode: prove the pinned tab is still the one this page opened. gstack only warns when ``--tab-id`` names
        a tab that is gone and then runs the command on the active tab, which is the user's; the token this page wrote into
        the tab's ``window.name`` is the check gstack does not make. Before the token exists (the first navigation is still
        settling) the tab list is the proof."""
        if self._tab is None:
            raise BrowseError("refusing to read: no page open yet (capture mode reads only the tab it opened)")
        if self._token is None:
            if not self._tab_exists():
                raise BrowseError("the capture tab is gone (closed by the user or the page); refusing to touch another tab")
            return
        got = self._parse(self._pinned("js", "window.name", timeout=60))
        if got != self._token:
            raise BrowseError("the capture tab is gone (closed by the user or the page); refusing to touch another tab")

    def _check_host(self) -> None:
        """Capture mode: a read is refused before the first goto, once the tab is gone, and once the page has left the host
        that goto settled on (a redirect at goto is fine; drifting to another site afterwards, or to an ``about:``/``data:``
        page, is not)."""
        if not capture_mode():
            return
        self._assert_tab()
        here = _host(self.current_url())
        if here != self._landed:
            raise BrowseError(f"page moved from {self._landed} to {here or 'an unnamed page'}; refusing to read it")

    def _settle(self) -> str:
        """Wait for the first navigation to finish before recording where it landed: a shortener (t.co) answers with a
        page that redirects client-side, so the URL right after ``newtab`` is not the one the capture is on."""
        try:
            self._pinned("wait", "--networkidle", timeout=120)
        except (BrowseError, subprocess.TimeoutExpired):
            pass
        last = self.current_url()
        for _ in range(4):
            time.sleep(0.4)
            now = self.current_url()
            if now == last:
                break
            last = now
        return last

    def goto_sync(self, url: str, wait_until: str = None, **_):
        if capture_mode():
            if not _host(url):
                raise BrowseError(f"refusing to open {url!r}: a capture visits http(s) pages only")
            if self._landed is not None and _host(url) != self._landed:   # the host is fixed for the life of the page
                raise BrowseError(f"refusing to leave {self._landed} for {_host(url)}; a capture stays on the host it landed on")
            if self._tab is None:
                self.new_tab()   # an empty tab first, so a navigation that fails never leaves a tab nobody owns
            if self._token is None:   # the tab's first navigation: settle, prove the tab, fix the host, mark the tab
                self._assert_tab()
                self._pinned("goto", url, timeout=180)
                landed = _host(self._settle())
                self._assert_tab()   # a tab closed meanwhile would have made every call above land on the user's tab
                if not landed:
                    raise BrowseError(f"{url} settled on an unnamed or non-http(s) page; refusing to read it")
                if self._landed is None:
                    self._landed = landed
                elif landed != self._landed:
                    raise BrowseError(f"page moved from {self._landed} to {landed or 'an unnamed page'}; refusing to read it")
                token = "pp-" + secrets.token_hex(8)   # claim only an unnamed tab on the landed host: the tab list was checked a
                marked = self._parse(self._pinned(   # moment ago, and this closes most of the gap to a same-host user tab
                    "js", f"(window.name === '' && {_HOST_JS} === {json.dumps(self._landed)} ? (window.name = {json.dumps(token)}, 1) : 0)", timeout=60))
                if marked != 1:
                    raise BrowseError("the capture tab already carries a name or is not where it settled; refusing to claim it")
                self._token = token
            else:   # later gotos stay in that tab and on that host; the token guards the navigation itself
                moved = self._parse(self._pinned("js", f"(window.name === {json.dumps(self._token)} ? (location.assign({json.dumps(url)}), 1) : 0)", timeout=60))
                if moved != 1:
                    raise BrowseError("the capture tab is gone (closed by the user or the page); refusing to touch another tab")
                try:
                    self._pinned("wait", "--networkidle", timeout=120)
                except (BrowseError, subprocess.TimeoutExpired):
                    pass
                self._check_host()   # a server-side redirect off the host fails here, not at the next read
        else:
            self._run("goto", url, timeout=180)
        if wait_until == "networkidle":
            try:
                self._pinned("wait", "--networkidle", timeout=120)
            except BrowseError:
                pass  # best-effort, same as Playwright's soft timeout

    async def goto(self, url: str, wait_until: str = None, **_):
        self.goto_sync(url, wait_until=wait_until)

    def wait_for_selector_sync(self, selector: str, timeout: int = 15000, **_):
        """Wait for a selector, matching Playwright's semantics.

        `$B wait` refuses a selector that matches more than one element
        ("Selector matched multiple elements"). Playwright waits for the FIRST
        match and does not care how many there are — and callers rely on that:
        `wait_for_selector("article")` is how every X capture starts, and an X
        status page always has several.

        Multiple matches mean the selector is present, which is the entire
        question being asked. Treating it as failure — and reporting it as
        "selector never appeared", the opposite of what happened — sent callers
        looking for a page-load problem that did not exist.
        """
        self._check_host()
        try:
            self._pinned("wait", selector, timeout=max(5, int(timeout / 1000) + 5))
        except BrowseError as e:
            if "matched multiple elements" in str(e):
                return  # present, several times over — that is a pass
            raise BrowseError(f"selector never appeared: {selector} ({e})")

    async def wait_for_selector(self, selector: str, timeout: int = 15000, **_):
        self.wait_for_selector_sync(selector, timeout=timeout)

    async def wait_for_timeout(self, ms: int):
        """Playwright's page.waitForTimeout, in ms. Present so callers written
        in Playwright idiom do not have to be rewritten."""
        await asyncio.sleep(ms / 1000)

    def evaluate_sync(self, expression: str, *args):
        """Evaluate JS and return a Python value, like Playwright's page.evaluate.

        Two differences from a raw `$B js` call, both restoring Playwright
        semantics:

        1. `$B js` PRINTS its result, so objects and arrays would arrive as
           "[object Object]" unless serialised. Everything is wrapped in
           JSON.stringify and decoded here.
        2. `$B js` takes an expression, not a function plus arguments. Args are
           JSON-encoded and applied to the function literal. Silently dropping
           them — as this did until 2026-08-24 — is worse than failing: a
           thread-root walk passing `focalId` would see `undefined` and report
           "not a thread" for a real thread, with no error anywhere.
        """
        expr = expression.strip()
        head = expr.split("\n")[0]
        is_async = expr.startswith("async")
        body = expr[len("async"):].strip() if is_async else expr
        is_fn = body.startswith("()") or (body.startswith("(") and "=>" in body.split("\n")[0])

        if args:
            if not is_fn:
                raise BrowseError(
                    "evaluate() got arguments but the expression is not a function "
                    "literal; arguments can only be applied to a function"
                )
            packed = json.dumps(list(args))
            call = f"({expr})(...JSON.parse({json.dumps(packed)}))"
        elif is_fn:
            # a function literal must be invoked, not returned
            call = f"({expr})()"
        else:
            call = expr

        if is_async or "await " in expr:
            # `$B js` does NOT await promises — verified live 2026-08-24 against
            # gstack: an async IIFE with a real 300ms await prints nothing, and
            # JSON.stringify of the pending promise gives "{}". Either way the
            # caller gets an empty result that reads as success.
            #
            # There is no expression-level fix; the CLI returns before the
            # promise resolves. Hoist the waiting into Python instead:
            #
            #     for _ in range(15):
            #         if await page.evaluate("() => document.readyState === 'complete'"):
            #             break
            #         await page.wait_for_timeout(500)
            #
            # Failing here is the point. Returning None silently turned
            # "the scroll never ran" into "the page has no images".
            raise BrowseError(
                "evaluate() cannot run async JavaScript: `$B js` returns before a "
                "promise resolves, so the result is silently lost. Restructure as "
                "synchronous evaluate() calls with await page.wait_for_timeout(ms) "
                "between them, driving the loop from Python."
            )

        expr = call if "JSON.stringify" in head else f"JSON.stringify(({call}))"
        if capture_mode():
            if self._tab is None or self._landed is None or self._token is None:
                raise BrowseError("refusing to read: no page open yet (capture mode reads only the tab it opened)")
            # the tab and host checks run inside the same evaluation as the read, so nothing can change between the two
            expr = (f"((window.name === {json.dumps(self._token)} && {_HOST_JS} === {json.dumps(self._landed)}) "
                    f"? ({expr}) : {json.dumps(HOST_MISMATCH)})")
        raw = self._parse(self._pinned("js", expr, timeout=120))
        if capture_mode() and raw in (HOST_MISMATCH, json.dumps(HOST_MISMATCH)):
            raise BrowseError(f"the capture tab is gone or left {self._landed}; refusing to read it")
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except (ValueError, TypeError):
                return raw
        return raw

    async def evaluate(self, expression: str, *args):
        return self.evaluate_sync(expression, *args)

    def current_url(self) -> str:
        """The URL the browser is on right now (`$B url`).

        Playwright exposes this as the `page.url` attribute; `SyncBrowsePage`
        re-exposes it under that name so scripts written against Playwright's
        sync API do not have to special-case the adapter.
        """
        if capture_mode():
            if self._tab is None:
                raise BrowseError("refusing to read: no page open yet (capture mode reads only the tab it opened)")
            if self._token is not None:   # one guarded read: the URL comes back only from the tab carrying the token
                got = self._parse(self._pinned("js", f"(window.name === {json.dumps(self._token)} ? location.href : {json.dumps(HOST_MISMATCH)})", timeout=60))
                if got == HOST_MISMATCH or not isinstance(got, str):
                    raise BrowseError("the capture tab is gone (closed by the user or the page); refusing to touch another tab")
                return got
            self._assert_tab()   # no token yet: the tab list is the proof the pinned read reaches this page's tab
            out = self._pinned("url", timeout=60)
        else:
            out = self._run("url", timeout=60)
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        return lines[-1] if lines else ""

    # -- tabs ---------------------------------------------------------------
    #
    # Playwright's `context.expect_page()` + Cmd+Click has no equivalent over
    # the CLI: gstack has no element handles. Its tab commands are the seam
    # instead. Every id is required and must be an int: `$B closetab` and
    # `$B tab` with a missing id act on the ACTIVE tab, which may be one of
    # the user's own.

    @staticmethod
    def _require_tab_id(tab_id) -> str:
        if type(tab_id) is not int:  # bool is an int subclass; refuse it too
            raise TypeError(f"tab id must be an int, got {tab_id!r}")
        return str(tab_id)

    def new_tab(self, url: str = "") -> int:
        """Open `url` in a new tab, make it active, and return its id. Capture mode opens one tab, empty, from its first
        goto; a script that wants a second tab is refused, because every pinned command would still reach the first."""
        if capture_mode():
            if self._tab is not None:
                raise BrowseError("capture mode works in one tab; a second tab would not be read")
            if url:
                raise ValueError("capture mode opens its tab empty and navigates with goto")
        elif not url:
            raise ValueError("new_tab() needs a url")
        reply = self._parse(self._run("newtab", *([url] if url else []), "--json", timeout=60))
        tab_id = reply.get("tabId") if isinstance(reply, dict) else None
        if type(tab_id) is not int:
            raise BrowseError(f"`browse newtab` returned no tab id: {reply!r}")
        if capture_mode():
            self._own_tabs = self._own_tabs | {tab_id}
            self._tab = tab_id   # the one tab; goto_sync navigates it
        return tab_id

    def _require_own_tab(self, tab_id: int) -> str:
        sid = self._require_tab_id(tab_id)
        if capture_mode() and tab_id not in self._own_tabs:
            raise BrowseError(f"tab {tab_id} is not one this page opened; capture mode never touches the user's tabs")
        return sid

    def active_tab(self) -> int:
        """The id of the active tab, from the `→ [N]` marker in `$B tabs`. Capture mode answers with its own tab and never
        lists the user's (``$B tabs`` prints every tab's URL and title)."""
        if capture_mode():
            if self._tab is None:
                raise BrowseError("no page open yet (capture mode reads only the tab it opened)")
            return self._tab
        for line in self._run("tabs", timeout=60).splitlines():
            stripped = line.strip()
            if stripped.startswith("→ ["):
                return int(stripped[3:stripped.index("]")])
        raise BrowseError("`browse tabs` marked no active tab")

    def switch_tab(self, tab_id: int) -> None:
        sid = self._require_own_tab(tab_id)
        if capture_mode():
            return   # already pinned to it; `tab N` would move the user's focus
        self._run("tab", sid, timeout=60)

    def close_tab(self, tab_id: int) -> None:
        sid = self._require_own_tab(tab_id)
        if capture_mode():
            self._run("closetab", sid, "--tab-id", sid, timeout=60)
            self._own_tabs = self._own_tabs - {tab_id}
            if self._tab == tab_id:
                self._tab, self._token = None, None   # _landed stays: a reopened tab keeps the host
            return
        self._run("closetab", sid, timeout=60)


def _make_page(quiet: bool) -> "BrowsePage":
    """Build the page; in capture mode a missing gstack binary ends the script with CAPTURE_EXIT like a missing daemon."""
    try:
        return BrowsePage(quiet=quiet)
    except RuntimeError as e:
        if capture_mode():
            print(f"browse: {e}", file=sys.stderr)
            sys.exit(CAPTURE_EXIT)
        raise


def _connect_or_exit(page: "BrowsePage") -> None:
    """Connect; in capture mode a missing or launched daemon ends the script with CAPTURE_EXIT so the worker can file the
    sign-in task instead of guessing from a traceback."""
    try:
        page.connect()
    except BrowseUnavailable as e:
        print(f"browse: {e}", file=sys.stderr)
        sys.exit(CAPTURE_EXIT)


class browse_page:
    """`async with browse_page() as page:` — mirrors the async_playwright() block."""

    def __init__(self, quiet: bool = False):
        self._page = _make_page(quiet)

    async def __aenter__(self) -> BrowsePage:
        _connect_or_exit(self._page)
        return self._page

    async def __aexit__(self, *exc):
        self._page.close()
        return False


class SyncBrowsePage:
    """Blocking mirror of `BrowsePage`, shaped like Playwright's **sync** API.

    `x_extract` / `xpost_download` were written against `playwright.sync_api`:
    they call `page.evaluate(...)` for a value, read `page.url` as an
    attribute, and sleep with `time.sleep`. `BrowsePage`'s surface is `async`,
    so handing those modules a `BrowsePage` gives them coroutine objects that
    are never awaited — every extraction would come back empty, which is
    exactly the silent-success failure this adapter exists to prevent.

    This wraps the same `BrowsePage` (same `connect()`, same headed-mode
    enforcement, same `$B` process) and exposes the sync names on top of the
    `*_sync` cores, so there is one implementation, not two.
    """

    def __init__(self, page: "BrowsePage"):
        self._page = page

    @property
    def url(self) -> str:
        return self._page.current_url()

    def goto(self, url: str, **kwargs):
        return self._page.goto_sync(url, wait_until=kwargs.get("wait_until"))

    def wait_for_selector(self, selector: str, timeout: int = 15000, **_):
        return self._page.wait_for_selector_sync(selector, timeout=timeout)

    def wait_for_timeout(self, ms: int):
        time.sleep(ms / 1000)

    def evaluate(self, expression: str, *args):
        return self._page.evaluate_sync(expression, *args)

    def cookies(self) -> list:
        return self._page.cookies()

    def new_tab(self, url: str) -> int:
        return self._page.new_tab(url)

    def active_tab(self) -> int:
        return self._page.active_tab()

    def switch_tab(self, tab_id: int) -> None:
        self._page.switch_tab(tab_id)

    def close_tab(self, tab_id: int) -> None:
        self._page.close_tab(tab_id)


class sync_browse_page:
    """`with sync_browse_page() as page:` — the sync twin of `browse_page()`.

    Same guarantees: connects the gstack daemon, refuses anything but `headed`
    mode, and never disconnects on exit.
    """

    def __init__(self, quiet: bool = False):
        self._page = _make_page(quiet)

    def __enter__(self) -> SyncBrowsePage:
        _connect_or_exit(self._page)
        return SyncBrowsePage(self._page)

    def __exit__(self, *exc):
        self._page.close()
        return False
