"""Governed harvest/pilot loop — ALL safety controls wired into a live loop.

The Phase-1 controls existed as tested pure functions but nothing called
them. This loop calls every one, against the live GStack session, in order:

  Per-action jitter
  - Pacer.scroll_dwell()  between every scroll
  - Pacer.read_dwell()    on profile load
  - Pacer.scroll_fraction() -> variable scroll DISTANCE (not a fixed jump)
  - Pacer.should_backtrack() -> occasional short scroll-up + pause (re-read)

  Volume / time shape (the signals per-action jitter does NOT cover, §8.1)
  - throttle_delay()      caps renders/hour so raw volume stays human-shaped
  - Pacer.should_break()  -> Pacer.session_break_seconds() long idle every
                             max_session_minutes of activity

  Stop / recover
  - detect_abort()        after every page load / scroll
  - is_challenge()        -> immediate hard stop, never retried
  - backoff_delays()      on rate_limited: jittered retries, then stop
  - Budget                one render per distinct post, persisted, + hard cap
  - login-wall preflight  refuses to start on an unusable session

Talks to the browser only through the injected `browser` adapter and the
injected `clock`/`sleep`, so the whole control flow is unit-testable with a
fake browser and a fake clock — no live X.
"""
import datetime
import os
from urllib.parse import unquote

from x_session import (
    Pacer, Budget, detect_abort, is_challenge, backoff_delays, throttle_delay,
)
from x_snowflake import timestamp_ms
from x_state import ArchiveState


def _post_record(handle, status_id, author=None):
    """Durable enumeration record for one post. `date` is derived from the
    Snowflake id (deterministic — no clock read), not scraped. `author` is the
    handle in the post's permalink (another account for a repost or a reply's
    parent); `own` says whether it is the catalogued account's post."""
    author = author or handle
    ms = timestamp_ms(status_id)
    date = datetime.datetime.fromtimestamp(
        ms / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    return {
        "status_id": status_id,
        "date": date,
        "url": f"https://x.com/{author}/status/{status_id}",
        "author": author,
        "own": author.lower() == handle.lower(),
        "status": "enumerated",   # ids captured; text/media extraction is a later phase
    }


def governed_pilot(
    handle,
    target_dir,
    day,
    config,
    *,
    max_posts=12,
    max_ticks=None,
    stall_ticks=None,
    max_renavigations=20,
    tab="",
    keep_all_authors=False,
    start_url=None,
    seed=1,
    browser=None,
    clock=None,
    sleep=None,
):
    """Run a fully-governed enumeration loop against the open browser session.

    config keys used: scroll_dwell_range, read_dwell_range, max_session_minutes,
    session_break_range, daily_render_budget, max_posts_per_hour.

    Returns a dict describing the outcome, the governors that fired
    (breaks taken, throttle waits, backoffs, backtracks), and the collected IDs.

    Catalog mode: when the browser offers collect_status_links() ("author/id"),
    only the account's own posts are kept, so reposts of other authors never
    enter the catalog. Posts already in posts.jsonl are not re-appended or
    re-charged, so a run stopped by a challenge resumes cleanly; max_posts
    counts posts new to the catalog. stall_ticks stops the run with outcome
    "end_of_timeline" (and enumeration_complete) after that many consecutive
    scrolls reveal no post this run had not already seen. tab (e.g.
    "with_replies") picks the profile tab; keep_all_authors keeps every post the
    tab renders, each record carrying its permalink author.
    """
    if browser is None:
        import x_browse as browser
    if clock is None:
        import time
        clock = time.monotonic
    if sleep is None:
        import time
        sleep = time.sleep
    if max_ticks is None:
        max_ticks = max_posts * 6

    # Hard gate: never operate headless. Refuse before any browsing if the
    # session isn't a real visible headed window (design §8.2). Checked every
    # run because the browse server can silently drift out of headed mode.
    if not browser.is_headed():
        return {
            "outcome": "aborted", "stage": "headed_check", "reason": "not_headed",
            "hard_stop": True, "collected": [],
            "detail": "browser is not in headed mode; reconnect with `browse connect`",
        }

    pacer = Pacer(seed, config)
    state = ArchiveState(os.path.join(target_dir, handle))
    budget = Budget(state, day, config.get("daily_render_budget", 5500))
    max_per_hour = config.get("max_posts_per_hour", 500)

    render_ts = []            # clock() timestamp per rendered post (rate ceiling)
    events = {"breaks": 0, "throttle_waits": 0, "backoffs": 0, "backtracks": 0,
              "renavigations": 0}
    # start_url (e.g. a search) replaces the profile as the page to scroll; its
    # query string is then part of "still on the right page".
    profile_url = start_url or f"https://x.com/{handle}" + (f"/{tab}" if tab else "")
    last_break_at = clock()
    active_limit = pacer.active_limit_minutes()   # break after 12-17 min, redrawn each cycle

    prior = {p["status_id"] for p in state.read_posts()}
    own = handle.lower()

    def _collect():
        links = getattr(browser, "collect_status_links", None)
        if links is None:
            return [(handle, sid) for sid in browser.collect_status_ids()]
        out = []
        for link in links():
            author, _, sid = link.rpartition("/")
            if sid and (keep_all_authors or author.lower() == own):
                out.append((author, sid))
        return out

    def _norm(url):
        url = unquote(url.strip())
        if not start_url:
            url = url.split("?")[0]
        return url.rstrip("/").lower()

    def _here():
        return _norm(browser.current_url())

    def _probe(stage):
        reason = detect_abort(browser.page_text(), browser.current_url())
        if reason is None:
            return None
        return {"stage": stage, "reason": reason, "hard_stop": is_challenge(reason)}

    def _result(outcome, seen, ticks, extra=None):
        state.write_manifest({
            "handle": handle,
            "enumeration_strategy": "timeline-pilot",
            "enumeration_complete": outcome == "end_of_timeline",
            "day": day,
            "outcome": outcome,
            "post_count": len(prior | seen),
            "collected": sorted(prior | seen),
        })
        r = {
            "outcome": outcome,
            "collected": sorted(prior | seen),
            "new_this_run": len(seen),
            "ticks": ticks,
            "budget_charged": len(seen),
            "budget_remaining": budget.remaining(),
            "events": events,
        }
        if extra:
            r.update(extra)
        return r

    # Preflight: usable, logged-in session?
    ab = _probe("preflight")
    if ab:
        return _result("aborted", set(), 0, ab)

    # Reuse the tab when it is already on the profile: a reload would throw away
    # the scroll depth and is one more page load X sees for no reason.
    if _here() != _norm(profile_url):
        browser.goto(profile_url)
        sleep(pacer.read_dwell(500))
        events["reused_open_page"] = False
    else:
        events["reused_open_page"] = True
    ab = _probe("profile_load")
    if ab and ab["hard_stop"]:
        return _result("aborted", set(), 0, ab)

    seen = set()              # new to the catalog this run (charged, appended)
    observed = set()          # every own post rendered this run, known or new
    stall = 0
    ticks = 0
    while len(seen) < max_posts and ticks < max_ticks and not budget.exhausted():
        # 1. collect + charge budget for new posts; record render time
        fresh = False
        for author, sid in _collect():
            if sid not in observed:
                observed.add(sid)
                fresh = True
            if sid in prior:
                continue
            if sid not in seen and len(seen) < max_posts:
                seen.add(sid)
                budget.charge(1)
                render_ts.append(clock())
                state.append_post(_post_record(handle, sid, author))   # durable, incremental

        if stall_ticks is not None and ticks > 0:
            stall = 0 if fresh else stall + 1
            if stall >= stall_ticks:
                return _result("end_of_timeline", seen, ticks)

        # 2. volume ceiling: sleep if we'd exceed renders/hour
        wait = throttle_delay(render_ts, clock(), max_per_hour)
        if wait > 0:
            events["throttle_waits"] += 1
            sleep(wait)

        # 3. variable-distance scroll (+ occasional backtrack re-read)
        vh = browser.viewport_height()
        browser.scroll_by(int(pacer.scroll_fraction() * vh))
        if pacer.should_backtrack():
            events["backtracks"] += 1
            browser.scroll_by(-int(0.3 * vh))
            sleep(pacer.scroll_dwell())
        sleep(pacer.scroll_dwell())
        ticks += 1

        # 4. abort check with backoff-and-recover on throttle
        ab = _probe(f"scroll_tick_{ticks}")
        if ab:
            if ab["hard_stop"]:
                return _result("aborted", seen, ticks, ab)
            # rate_limited: jittered backoff, then re-check; give up after retries
            recovered = False
            for delay in backoff_delays(3, seed + ticks):
                events["backoffs"] += 1
                sleep(delay)
                ab2 = _probe(f"backoff_{ticks}")
                if ab2 is None:
                    recovered = True
                    break
                if ab2["hard_stop"]:
                    return _result("aborted", seen, ticks, ab2)
            if not recovered:
                return _result("throttled", seen, ticks, ab)

        # 4b. still on the profile? A stray click (the browser is the user's own
        #     Chrome) can leave the tab on another page, where every scroll finds
        #     nothing of this account and the stall rule would falsely declare the
        #     timeline finished. Go back (with human dwells) and rescan from the top.
        here = _here()
        if here != _norm(profile_url):
            if events["renavigations"] >= max_renavigations:
                return _result("aborted", seen, ticks, {
                    "stage": f"scroll_tick_{ticks}", "reason": "navigated_away",
                    "hard_stop": True, "detail": here})
            events["renavigations"] += 1
            sleep(pacer.read_dwell(500))
            browser.goto(profile_url)
            sleep(pacer.read_dwell(500))
            observed.clear()
            stall = 0
            continue

        # 5. session break: long idle once the randomized active window (12-17
        #    min, redrawn each cycle) elapses
        minutes_active = (clock() - last_break_at) / 60.0
        if minutes_active > active_limit:
            events["breaks"] += 1
            sleep(pacer.session_break_seconds())
            last_break_at = clock()
            active_limit = pacer.active_limit_minutes()

    return _result("ok", seen, ticks, {"hit_cap": len(seen) >= max_posts})
