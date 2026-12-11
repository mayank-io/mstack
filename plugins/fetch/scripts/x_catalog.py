"""Catalog every post URL on an X account, without opening any post.

Scrolls the profile's Posts tab in the user's headed gstack browser through
x_pilot.governed_pilot, which owns all pacing and safety: a random human dwell
after every scroll and page load, occasional back-scrolls, long session
breaks, an hourly ceiling, and a hard stop on any bot check or login wall.
Only the account's own posts are kept (reposts of other authors are dropped).

The catalog is <out_root>/<handle>/.x-archive/posts.jsonl, one
{"status_id", "date", "url", "status": "enumerated"} per line. Re-running
resumes: catalogued posts are skipped, so after a bot check is cleared by hand
the same command picks up where it stopped.

Run: python3 x_catalog.py <handle> <out_root> [max_new_posts]
stdout: the run summary as JSON. Exit 0 done, 2 usage, 3 not headed or not
logged in, 4 bot check (hard stop), 5 rate limited after backoff,
6 the tab kept leaving the profile (retryable).
"""
import datetime
import json
import re
import sys

from x_pilot import governed_pilot

USAGE = "usage: x_catalog.py <handle> <out_root> [max_new_posts]"
CFG = {"scroll_dwell_range": [2.5, 7.0], "read_dwell_range": [8, 35],
       "session_active_range": [12, 17], "session_break_range": [600, 1800],
       "daily_render_budget": 5500, "max_posts_per_hour": 500}
STALL_TICKS = 8          # consecutive scrolls with nothing new == end of timeline
DEFAULT_MAX_NEW = 5000
HANDLE_RE = re.compile(r"^@?[A-Za-z0-9_]{1,15}$")

EXIT_CODES = {"ok": 0, "end_of_timeline": 0, "throttled": 5}
ABORT_EXIT = {"challenge": 4, "interstitial": 4, "locked": 4,
              "login_wall": 3, "not_headed": 3, "rate_limited": 5,
              "navigated_away": 6}


def exit_code(result: dict) -> int:
    """Map a governed_pilot result to the CLI exit code."""
    if result["outcome"] == "aborted":
        return ABORT_EXIT.get(result.get("reason"), 4)
    return EXIT_CODES.get(result["outcome"], 4)


def parse_args(argv):
    """`(handle, out_root, max_new)`, or exit 2 with usage on stderr."""
    if len(argv) not in (2, 3) or not HANDLE_RE.match(argv[0]):
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    try:
        max_new = int(argv[2]) if len(argv) == 3 else DEFAULT_MAX_NEW
    except ValueError:
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    return argv[0].lstrip("@"), argv[1], max_new


def main(argv=None):
    handle, out_root, max_new = parse_args(sys.argv[1:] if argv is None else argv)
    day = datetime.date.today().isoformat()
    result = governed_pilot(handle, out_root, day, CFG, max_posts=max_new,
                            max_ticks=max_new * 6, stall_ticks=STALL_TICKS,
                            seed=int(datetime.datetime.now().timestamp()))
    summary = {k: v for k, v in result.items() if k != "collected"}
    summary["handle"] = handle
    summary["catalogued"] = len(result["collected"])
    print(json.dumps(summary, indent=2))
    return exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
