"""Screen matching across sizes on synthetic screens: the same screen in a different layout pairs; a wide-only pane
stays unmatched."""

from __future__ import annotations

from appscreenmap.core.match import THRESHOLD, match, score


def _s(sid, activity, path, ids, texts, **kw):
    return {
        "id": sid,
        "kind": "app",
        "activity": activity,
        "reach_path": [{"label": p} for p in path],
        "tokens": [f"S:View|{i}" for i in ids] + [f"T:{t}" for t in texts] + ["S:View|statusBarBackground"],
        **kw,
    }


HOME = ("dev.alpha.Main", [], ["list", "bottom_nav", "fab"], ["inbox", "alpha", "bravo"])
DETAIL = ("dev.alpha.Main", ["alpha"], ["title", "body", "reply"], ["alpha", "hello"])
SETTINGS = ("dev.alpha.Settings", ["settings"], ["theme", "font"], ["settings", "theme"])


def test_same_screen_in_another_layout_pairs():
    phone = [_s("s001", *HOME), _s("s002", *DETAIL), _s("s003", *SETTINGS)]
    # Tablet: rail instead of bottom bar (ids differ a little), list-detail shows the detail pane on home.
    tablet = [
        _s(
            "s101",
            "dev.alpha.Main",
            [],
            ["list", "nav_rail", "fab", "detail_pane"],
            ["inbox", "alpha", "bravo", "hello"],
        ),
        _s("s102", *DETAIL),
        _s("s103", *SETTINGS),
    ]
    m = match(phone, tablet)
    assert {a: b for a, (b, _) in m["pairs"].items()} == {"s001": "s101", "s002": "s102", "s003": "s103"}
    assert m["only_left"] == [] and m["only_right"] == []


def test_wide_only_pane_stays_unmatched():
    phone = [_s("s001", *HOME)]
    tablet = [
        _s("s101", *HOME),
        _s("s102", "dev.alpha.Main", ["more"], ["side_panel", "stats"], ["usage", "storage"]),
    ]
    m = match(phone, tablet)
    assert m["pairs"]["s001"][0] == "s101" and m["only_right"] == ["s102"]


def test_pairs_are_one_to_one():
    phone = [_s("s001", *DETAIL), _s("s002", *DETAIL)]
    tablet = [_s("s101", *DETAIL)]
    m = match(phone, tablet)
    assert len(m["pairs"]) == 1 and len(m["only_left"]) == 1


def test_chrome_alone_never_matches():
    a = _s("s001", "dev.alpha.A", ["x"], [], [])
    b = _s("s101", "dev.alpha.B", ["y"], [], [])
    assert score(a, b) < THRESHOLD and match([a], [b])["pairs"] == {}


def test_system_screens_take_no_part():
    phone = [_s("s001", *HOME, kind="system")]
    assert match(phone, [_s("s101", *HOME)])["pairs"] == {}
