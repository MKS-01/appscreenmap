from __future__ import annotations

import json
import re

from appscreenmap.exporters.maestro import maestro_flow
from appscreenmap.exporters.mermaid import mermaid
from appscreenmap.testkit.helpers import PKG


def _map_dict():
    return {
        "run": {"id": "r1", "app": {"package": PKG}, "device": {"width": 1080, "height": 2400}},
        "screens": [
            {
                "id": "s001",
                "kind": "app",
                "title": "Sign in",
                "reach_path": [],
                "elements": [],
                "autofill": [{"selector": {"point": [540, 460]}, "value": "qa@x.dev"}],
            },
            {
                "id": "s002",
                "kind": "app",
                "title": "Home",
                "autofill": [],
                "elements": [{"text": "Home", "rid": "", "kind": "button"}],
                "reach_path": [
                    {
                        "screen": "s001",
                        "action": "click",
                        "label": "Sign in",
                        "selector": {"id": f"{PKG}:id/submit", "text": "Sign in", "point": [540, 900]},
                        "scroll_depth": 0,
                    }
                ],
            },
            {
                "id": "s003",
                "kind": "app",
                "title": "Item (1)",
                "autofill": [],
                "elements": [],
                "reach_path": [
                    {
                        "screen": "s002",
                        "action": "click",
                        "label": "Item (1)",
                        "selector": {"text": "Item (1)", "point": [540, 1900]},
                        "scroll_depth": 2,
                    }
                ],
            },
            {"id": "x:com.android.chrome", "kind": "external", "title": "com.android.chrome"},
        ],
        "transitions": [
            {"from": "s001", "to": "s002", "label": "Sign in", "action": "click"},
            {"from": "s002", "to": "x:com.android.chrome", "label": 'Open "site"', "action": "click"},
        ],
    }


def test_maestro_flow_replays_autofill_and_path():
    d = _map_dict()
    flow = maestro_flow(d, d["screens"][1])
    assert f"appId: {PKG}" in flow
    assert '- inputText: "qa@x.dev"' in flow
    assert "hideKeyboard" not in flow  # on Android it presses Back
    assert f'- tapOn: {{ id: "{PKG}:id/submit" }}' in flow
    assert '- assertVisible: "Home"' in flow
    flow3 = maestro_flow(d, d["screens"][2])
    assert "scrollUntilVisible" in flow3 and 'text: "Item \\\\(1\\\\)"' in flow3


def _tap(rows, i, scroll_depth=0, action="click"):
    """The flow for a step on row `i` of a screen whose rows all share the id `row`."""
    els = [
        {"key": f"k{n}", "rid": "row", "action": "click", "bounds": [0, 200 * n, 1080, 200 * n + 200], **r}
        for n, r in enumerate(rows)
    ]
    d = _map_dict()
    d["screens"][1]["elements"] = els
    d["screens"][2]["reach_path"] = [
        {
            "screen": "s002",
            "key": f"k{i}",
            "action": action,
            "label": els[i]["label"],
            "selector": {"id": "row", "point": [540, 1200]},
            "scroll_depth": scroll_depth,
        }
    ]
    return maestro_flow(d, d["screens"][2])


def _child_text(flow):
    return re.compile(json.loads(re.search(r'containsDescendants: \[\{ text: (".*?") \}\]', flow)[1]))


def test_maestro_flow_tells_rows_with_the_same_id_apart():
    rows = [{"label": "Account settings"}, {"label": "Help (24/7)"}, {"label": "Terms"}]
    want = '{ id: "row", containsDescendants: [{ text: "Help \\\\(24/7\\\\)" }] }'
    assert f"- tapOn: {want}" in _tap(rows, 1)
    assert f"    element: {want}" in _tap(rows, 1, scroll_depth=2)
    own = [{"label": "Mon", "text": "Mon"}, {"label": "Tue", "text": "Tue"}]
    assert '- tapOn: { id: "row", text: "Tue" }' in _tap(own, 1)
    assert '- tapOn: { id: "row" }' in _tap(rows[:1], 0)


def test_maestro_flow_matches_a_child_text_the_label_joined_or_cut():
    rx = _child_text(_tap([{"label": "Help"}, {"label": "Terms / Privacy"}], 1))
    assert rx.fullmatch("Terms") and rx.fullmatch("Terms / Privacy") and not rx.fullmatch("Help")
    long = "x" * 78 + " / more text"
    assert _child_text(_tap([{"label": "Help"}, {"label": long[:80]}], 1)).fullmatch(long[:78])
    ago = [{"label": "2 min ago / Alpha"}, {"label": "5 min ago / Bravo"}]
    assert _child_text(_tap(ago, 1)).fullmatch("Bravo")


def test_maestro_flow_never_picks_a_cut_text_another_row_could_match():
    title = "7 small habits that keep a long running side project moving all year round"
    rows = [{"label": "Morning news / By alpha"}, {"label": f"{title} / By bravo"[:80]}]
    assert _child_text(_tap(rows, 1)).fullmatch(title)
    twins = [{"label": f"{title} / By alpha"[:80]}, {"label": f"{title} / By bravo"[:80]}]
    assert "- tapOn: { point:" in _tap(twins, 1)


def test_maestro_flow_does_not_take_a_long_press_for_a_second_row():
    both = [{"label": "Save", "bounds": [0, 0, 9, 9], "action": a} for a in ("click", "long_click")]
    assert '- tapOn: { id: "row" }' in _tap(both, 0)
    assert '- longPressOn: { id: "row" }' in _tap(both, 1, action="long_click")


def test_maestro_flow_taps_the_recorded_point_when_nothing_names_a_repeated_id():
    rows = [{"label": "row"}, {"label": "row"}]
    assert '- tapOn: { point: "50%,50%" }' in _tap(rows, 1)
    scrolled = _tap(rows, 1, scroll_depth=2)
    assert scrolled.count('- swipe: { start: "50%,80%", end: "50%,20%", duration: 600 }') == 2
    assert "scrollUntilVisible" not in scrolled


def test_mermaid_escapes_ids_and_quotes():
    out = mermaid(_map_dict())
    assert out.startswith("flowchart LR")
    assert "x_com_android_chrome" in out and '"' not in out.split("-->|")[-1].split("|")[0].strip('"')
