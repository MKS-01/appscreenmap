"""Size checks on a synthetic canvas: a phone crawl plus a tablet device run (1280×800 dp at 2 px/dp)."""

from __future__ import annotations

from appscreenmap.adaptive import build_audit, load_rules, parse_plist
from appscreenmap.adaptive.sizes import check, with_sizes

W, H = 2560, 1600  # tablet px; 1280×800 dp
TABLET = {"id": "tablet-landscape", "profile": "tablet", "width_dp": 1280, "height_dp": 800,
          "window_class": "expanded", "orientation": "landscape"}  # fmt: skip


def _el(kind, label, bounds, **kw):
    return {
        "kind": kind,
        "label": label,
        "bounds": bounds,
        "status": "done",
        "rid": f"dev.alpha:id/{label}",
        **kw,
    }


def _screen(sid, title, elements, patterns=(), condition="tablet-landscape", w=W, h=H, **kw):
    return {"id": sid, "kind": "app", "title": title, "width": w, "height": h, "patterns": list(patterns),
            "elements": elements, **({"condition": condition} if condition else {}), **kw}  # fmt: skip


def _canvas(screens, matches=None):
    return {
        "run": {
            "scenarios": [
                {"id": "sc1", "label": "Phone"},
                {"id": "sc2", "label": "Tablet", "condition": TABLET, "device": {"name": "Medium Tablet"}},
            ]
        },
        "screens": screens,
        **({"matches": matches} if matches else {}),
    }


GOOD = [
    _el("button", "save", [1100, 1400, 1460, 1496]),
    _el("nav", "home", [0, 200, 160, 360]),  # a rail on the left: fine
    _el("input", "name", [400, 300, 1400, 400]),
]


def test_a_screen_built_for_the_size_has_no_findings():
    assert check(_canvas([_screen("s101", "Home", GOOD)])) == {}


def test_each_size_bug_is_found_once_on_its_screen():
    nav = [
        _el("nav", n, [i * 640, 1500, (i + 1) * 640, 1600])
        for i, n in enumerate(("home", "search", "you", "more"))
    ]
    screens = [
        _screen("s101", "Home", nav + [_el("button", "go", [1000, 600, 1200, 700])], patterns=["bottom_nav"]),
        _screen("s102", "Profile", [_el("input", "email", [40, 300, 2520, 400]), _el("button", "save", [40, 500, 2520, 600])]),
        _screen("s103", "Inbox", [_el("list_item", f"row{i}", [0, 200 + i * 200, 2560, 380 + i * 200]) for i in range(4)],
                patterns=["list"]),
        _screen("s105", "Cut", [_el("button", "next", [2400, 1500, 2700, 1600])]),
    ]  # fmt: skip
    found = check(_canvas(screens))
    assert {k[0]: v["screens"] for k, v in found.items()} == {
        "bottom-nav-expanded": ["s101"],
        "stretched-controls": ["s102"],
        "single-pane-expanded": ["s103"],
        "clipped-after-resize": ["s105"],
    }
    assert found[("stretched-controls", "tablet-landscape")]["items"] == [
        "Profile: email 1240 dp wide",
        "Profile: save 1240 dp wide",
    ]
    assert found[("bottom-nav-expanded", "tablet-landscape")]["elements"][0][
        "bounds"
    ]  # evidence crop in the report


def test_phone_screens_are_not_size_checked():
    nav = [_el("nav", n, [i * 270, 2200, (i + 1) * 270, 2340]) for i in range(4) for n in ("x",)]
    assert (
        check(
            _canvas([_screen("s001", "Home", nav, patterns=["bottom_nav"], condition=None, w=1080, h=2340)])
        )
        == {}
    )


def test_a_control_missing_at_a_size_is_named():
    phone = _screen(
        "s001",
        "Home",
        [_el("button", "share", [10, 10, 200, 200]), _el("button", "save", [10, 300, 200, 500])],
        condition=None,
        w=1080,
        h=2340,
    )
    tablet = _screen("s101", "Home", GOOD)
    found = check(
        _canvas(
            [phone, tablet], {"s001": {"tablet-landscape": {"screen": "s101", "score": 0.8, "by": "auto"}}}
        )
    )
    assert found[("controls-missing-at-size", "tablet-landscape")]["items"] == ["Home: share"]  # fmt: skip


def test_audit_gains_size_findings_naming_the_device():
    cat = load_rules()
    base = build_audit(
        parse_plist({"UIApplicationSceneManifest": {}, "UIDeviceFamily": [1, 2], "DTXcode": "2710"})
    )
    nav = [_el("nav", n, [i * 640, 1500, (i + 1) * 640, 1600]) for i, n in enumerate(("a", "b", "c", "d"))]
    out = with_sizes(base, _canvas([_screen("s101", "Home", nav, patterns=["bottom_nav"])]), cat)
    f = out["findings"][0]
    assert f["id"] == "adaptive::bottom-nav-expanded::tablet-landscape" and f["screens"] == ["s101"]
    assert (
        "Medium Tablet" in f["detail"]
        and "1280×800 dp" in f["detail"]
        and f["official_id"] == "Responsive_adaptive_layouts"
    )
    assert out["status"] == "warn" and "sizes checked on Medium Tablet" in out["summary"]
    assert next(m for m in out["metrics"] if m["label"] == "size checks")["value"] == "1 device"


def test_no_device_runs_leaves_the_audit_as_it_was():
    base = build_audit(
        parse_plist({"UIApplicationSceneManifest": {}, "UIDeviceFamily": [1, 2], "DTXcode": "2710"})
    )
    out = with_sizes(base, {"run": {}, "screens": []}, load_rules())
    assert out["summary"] == base["summary"] and out["findings"] == []


def test_letterboxing_reads_the_app_window_not_the_content(tmp_path):
    (tmp_path / "screens").mkdir()
    (tmp_path / "screens" / "s104.xml").write_text(
        '<hierarchy rotation="1"><node index="0" class="android.widget.FrameLayout" bounds="[580,0][1980,1600]">'
    )
    (tmp_path / "screens" / "s105.xml").write_text(
        '<hierarchy rotation="1"><node index="0" class="android.widget.FrameLayout" bounds="[0,0][2560,1600]">'
    )
    centred = [_el("button", "ok", [960, 600, 1600, 700])]  # a max-width layout: narrow content, full window
    screens = [
        _screen("s104", "Scanner", centred, hierarchy="screens/s104.xml"),
        _screen("s105", "Account", centred, hierarchy="screens/s105.xml"),
    ]
    found = check(_canvas(screens), tmp_path)
    assert list(found) == [("letterboxed", "tablet-landscape")]
    hit = found[("letterboxed", "tablet-landscape")]
    assert hit["items"] == ["Scanner: app window 700×800 dp on a 1280×800 dp display"]
    assert check(_canvas(screens)) == {}  # without the canvas folder the check is skipped


def test_a_device_run_that_is_not_merged_yet_is_checked_at_its_own_size():
    screen = _screen("s001", "Profile", [_el("input", "email", [40, 300, 2520, 400])], condition=None)
    data = {"run": {"condition": TABLET}, "screens": [screen]}
    assert list(check(data)) == [("stretched-controls", "tablet-landscape")]
