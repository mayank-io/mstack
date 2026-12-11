"""Catalog an X account's older posts by walking date-windowed searches.

A profile timeline stops loading after roughly the last two years. This walks
backwards from the oldest catalogued post to the account's join date, one
window at a time, scrolling the search `from:<handle> -filter:replies
since:<d> until:<d>` (Latest tab) through x_pilot.governed_pilot, so every
window gets the same human pacing, bot-check hard stop and resume rules as the
profile run. New posts go into the same catalog (posts.jsonl, deduplicated).

Between windows it rests a random 1-4 minutes, and it keeps the hourly post
ceiling across windows. Progress is persisted after every window in
.x-archive/search_walk.json, so a re-run continues from the next window.

Run: python3 x_search_walk.py <handle> <out_root> <joined YYYY-MM-DD> [span_days]
stdout: the walk summary as JSON. Exit codes as x_catalog.
"""
import datetime
import json
import os
import random
import sys
from urllib.parse import quote

from x_catalog import CFG, exit_code
from x_enumerate import next_window
from x_pilot import governed_pilot
from x_session import throttle_delay
from x_state import ArchiveState

USAGE = "usage: x_search_walk.py <handle> <out_root> <joined YYYY-MM-DD> [span_days]"
WINDOW_STALL_TICKS = 4       # a search window is short; 4 empty scrolls == its end
OVERFLOW_AT = 400            # a window this full is halved for the next one
REST_BETWEEN_WINDOWS = (60, 240)


def search_url(handle, since, until):
    """Latest-tab search for the account's own posts (no replies) in [since, until)."""
    q = f"from:{handle} -filter:replies since:{since.isoformat()} until:{until.isoformat()}"
    return f"https://x.com/search?q={quote(q)}&src=typed_query&f=live"


def _progress_path(out_root, handle):
    return os.path.join(out_root, handle, ".x-archive", "search_walk.json")


def _load_progress(out_root, handle):
    try:
        with open(_progress_path(out_root, handle)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_progress(out_root, handle, progress):
    path = _progress_path(out_root, handle)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(progress, f, indent=2)
    os.replace(tmp, path)


def walk(handle, out_root, joined, config=CFG, *, span_days=30, browser=None,
         clock=None, sleep=None, seed=None, max_windows=None):
    """Walk windows backwards from the oldest catalogued date (or the saved
    cursor) to `joined`. Returns a summary dict with an `outcome` as governed_pilot's."""
    import time
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    rng = random.Random(seed)
    state = ArchiveState(os.path.join(out_root, handle))
    progress = _load_progress(out_root, handle)
    if progress is None:
        dates = [p["date"] for p in state.read_posts()]
        start = (datetime.date.fromisoformat(min(dates)) + datetime.timedelta(days=1)
                 if dates else datetime.date.today() + datetime.timedelta(days=1))
        progress = {"cursor": start.isoformat(), "span_days": span_days, "windows": []}
    cursor = datetime.date.fromisoformat(progress["cursor"])
    span = progress["span_days"]
    hourly = []                                 # clock() per new post, across windows
    done = 0
    while cursor > joined and (max_windows is None or done < max_windows):
        since = max(joined, cursor - datetime.timedelta(days=span))
        url = search_url(handle, since, cursor)
        wait = throttle_delay(hourly, clock(), config.get("max_posts_per_hour", 500))
        if wait > 0:
            sleep(wait)
        result = governed_pilot(handle, out_root, datetime.date.today().isoformat(), config,
                                browser=browser, clock=clock, sleep=sleep,
                                seed=rng.randrange(1 << 30), start_url=url,
                                max_posts=OVERFLOW_AT * 4, max_ticks=OVERFLOW_AT,
                                stall_ticks=WINDOW_STALL_TICKS)
        if result["outcome"] not in ("ok", "end_of_timeline"):
            return {**{k: v for k, v in result.items() if k != "collected"},
                    "window": [since.isoformat(), cursor.isoformat()], "windows_done": done}
        new = result["new_this_run"]
        hourly.extend([clock()] * new)
        progress["windows"].append({"since": since.isoformat(), "until": cursor.isoformat(), "new": new})
        cursor = since
        span = next_window(new, OVERFLOW_AT, span)
        progress.update(cursor=cursor.isoformat(), span_days=span)
        _save_progress(out_root, handle, progress)
        done += 1
        if cursor > joined:
            sleep(rng.uniform(*REST_BETWEEN_WINDOWS))
    outcome = "end_of_timeline" if cursor <= joined else "ok"
    return {"outcome": outcome, "windows_done": done, "cursor": cursor.isoformat(),
            "catalogued": len(state.read_posts())}


def parse_args(argv):
    """`(handle, out_root, joined, span_days)`, or exit 2 with usage on stderr."""
    try:
        if len(argv) not in (3, 4):
            raise ValueError
        joined = datetime.date.fromisoformat(argv[2])
        span = int(argv[3]) if len(argv) == 4 else 30
        if span < 1:
            raise ValueError
    except ValueError:
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    return argv[0].lstrip("@"), argv[1], joined, span


def main(argv=None):
    handle, out_root, joined, span = parse_args(sys.argv[1:] if argv is None else argv)
    summary = walk(handle, out_root, joined, span_days=span)
    summary["handle"] = handle
    print(json.dumps(summary, indent=2))
    return exit_code(summary)


if __name__ == "__main__":
    sys.exit(main())
