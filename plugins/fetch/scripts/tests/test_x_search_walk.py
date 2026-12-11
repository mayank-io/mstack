import datetime
import json
from urllib.parse import unquote

import pytest

from x_search_walk import parse_args, search_url, walk
from x_state import ArchiveState

D = datetime.date
CFG = {"scroll_dwell_range": [2.5, 7.0], "read_dwell_range": [8, 35],
       "session_active_range": [12, 17], "session_break_range": [600, 1800],
       "daily_render_budget": 5500, "max_posts_per_hour": 500}


class Clock:
    def __init__(self):
        self.t = 0.0
    def now(self):
        return self.t
    def sleep(self, s):
        self.t += s


class SearchBrowser:
    """Serves search pages; `posts` maps window `since` date -> status links shown."""
    def __init__(self, posts, challenge_on=None):
        self.posts, self.url, self.gotos = posts, "https://x.com/example_acct", []
        self.challenge_on = challenge_on
        self._served = False
    def is_headed(self):
        return True
    def goto(self, url):
        self.gotos.append(url)
        self.url = url
        self._served = False
    def current_url(self):
        return self.url
    def page_text(self):
        if self.challenge_on and self.challenge_on in unquote(self.url):
            return "arkose check required"
        return "ordinary page"
    def viewport_height(self):
        return 900
    def scroll_by(self, px):
        pass
    def collect_status_links(self):
        if self._served:
            return []
        self._served = True
        for since, links in self.posts.items():
            if f"since:{since}" in unquote(self.url):
                return links
        return []


def _seed_catalog(tmp_path, oldest):
    st = ArchiveState(str(tmp_path / "example_acct"))
    st.append_post({"status_id": "9", "date": oldest, "url": "u", "status": "enumerated"})


def test_search_url_is_latest_tab_own_posts_window():
    u = unquote(search_url("example_acct", D(2024, 1, 1), D(2024, 1, 31)))
    assert "from:example_acct -filter:replies since:2024-01-01 until:2024-01-31" in u
    assert u.endswith("&f=live")


def test_walks_back_to_join_date_and_appends_to_catalog(tmp_path):
    _seed_catalog(tmp_path, "2025-01-26")
    fb = SearchBrowser({"2024-12-28": ["example_acct/500", "other/1"], "2024-11-01": ["example_acct/400"]})  # sparse window doubles the span: clamped to joined
    clk = Clock()
    out = walk("example_acct", str(tmp_path), D(2024, 11, 1), CFG, span_days=30,
               browser=fb, clock=clk.now, sleep=clk.sleep, seed=1)
    assert out["outcome"] == "end_of_timeline"
    ids = [p["status_id"] for p in ArchiveState(str(tmp_path / "example_acct")).read_posts()]
    assert ids == ["9", "500", "400"]
    windows = [unquote(g).split("since:")[1][:10] for g in fb.gotos]
    assert windows[0] == "2024-12-28" and windows[-1] == "2024-11-01"


def test_progress_resumes_from_next_window(tmp_path):
    _seed_catalog(tmp_path, "2025-01-26")
    clk = Clock()
    walk("example_acct", str(tmp_path), D(2024, 1, 1), CFG, browser=SearchBrowser({}),
         clock=clk.now, sleep=clk.sleep, seed=1, max_windows=1)
    fb = SearchBrowser({})
    walk("example_acct", str(tmp_path), D(2024, 1, 1), CFG, browser=fb,
         clock=clk.now, sleep=clk.sleep, seed=1, max_windows=1)
    assert "until:2024-12-28" in unquote(fb.gotos[0])


def test_challenge_stops_the_walk_and_keeps_the_cursor(tmp_path):
    _seed_catalog(tmp_path, "2025-01-26")
    clk = Clock()
    fb = SearchBrowser({}, challenge_on="since:2024-10-29")  # second window, span doubled to 60 days
    out = walk("example_acct", str(tmp_path), D(2024, 1, 1), CFG, browser=fb,
               clock=clk.now, sleep=clk.sleep, seed=1)
    assert out["outcome"] == "aborted" and out["reason"] == "challenge"
    prog = json.load(open(tmp_path / "example_acct" / ".x-archive" / "search_walk.json"))
    assert prog["cursor"] == "2024-12-28"


def test_parse_args():
    assert parse_args(["@example_acct", "/tmp/x", "2017-03-01"]) == ("example_acct", "/tmp/x", D(2017, 3, 1), 30)
    with pytest.raises(SystemExit):
        parse_args(["example_acct", "/tmp/x", "March 2017"])
