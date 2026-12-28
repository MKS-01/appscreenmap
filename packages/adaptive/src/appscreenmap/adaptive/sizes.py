"""Size checks (`detect: condition`): what a canvas's device runs show at each window size. Reads map.json only.

A screen is checked at the condition its device run recorded (`screen.condition`, the scenario's `condition`:
width / height in dp, window class). Screens with no condition (the phone crawl) are the baseline for the cross-size
checks, through `matches`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .audit import load_rules

MEDIUM_DP = 600
EXPANDED_DP = 840
COMPACT_HEIGHT_DP = 480
STRETCH = 0.85  # a control this share of the window width or wider is stretched
LETTERBOX = 0.9  # an app window narrower or shorter than this share of the display: letterboxed
_BOUNDS = re.compile(r'bounds="\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]"')
ACTIONS = ("button", "input", "toggle", "tab", "nav")
# Implemented here. Touch targets are the a11y audit's, which runs on every screen of the canvas, device runs
# included; state lost on rotate needs the crawler to act at each size.
RULES = (
    "letterboxed",
    "bottom-nav-expanded",
    "single-pane-expanded",
    "stretched-controls",
    "clipped-after-resize",
    "controls-missing-at-size",
)


def conditions(data: dict) -> dict[str, dict]:
    """{condition id: condition} from the canvas's scenarios (or a single device run)."""
    out = {}
    for sc in data["run"].get("scenarios") or []:
        if c := sc.get("condition"):
            out[c["id"]] = {**c, "device": (sc.get("device") or {}).get("name"), "scenario": sc.get("id")}
    if c := data["run"].get("condition"):
        out.setdefault(c["id"], {**c, "device": (data["run"].get("device") or {}).get("name")})
    return out


def _label(e: dict) -> str:
    return e.get("label") or (e.get("rid") or "").rsplit("/", 1)[-1] or e.get("class", "").rsplit(".", 1)[-1]


def _hit(
    found: dict, rule: str, cond: str, screen: dict, el: dict | None = None, item: str | None = None
) -> None:
    key = (rule, cond)
    f = found.setdefault(key, {"screens": [], "elements": [], "items": []})
    if screen["id"] not in f["screens"]:
        f["screens"].append(screen["id"])
    if el is not None and len(f["elements"]) < 20:
        f["elements"].append({"screen": screen["id"], "rid": el.get("rid") or "", "label": _label(el),
                              **({"bounds": el["bounds"]} if el.get("bounds") else {})})  # fmt: skip
    if item and item not in f["items"]:
        f["items"].append(item)


def window(run: Path | None, s: dict) -> tuple[int, int, int, int] | None:
    """The app window's bounds: the hierarchy's root node (a centred, max-width layout is not letterboxing)."""
    if run is None or not s.get("hierarchy"):
        return None
    try:
        with open(Path(run) / s["hierarchy"], errors="replace") as f:
            m = _BOUNDS.search(f.read(4096))
    except OSError:
        return None
    return tuple(int(x) for x in m.groups()) if m else None


def check(data: dict, run: Path | None = None) -> dict[tuple[str, str], dict]:
    """{(rule id, condition id): {"screens", "elements", "items"}} for every size problem on the canvas. `run` is
    the canvas folder, for the hierarchies (letterboxing); without it that check is skipped."""
    conds = conditions(data)
    by_id = {s["id"]: s for s in data["screens"]}
    found: dict[tuple[str, str], dict] = {}
    own = (data["run"].get("condition") or {}).get("id")  # a device run that isn't merged yet
    for s in data["screens"]:
        c = conds.get(s.get("condition") or own or "")
        if s.get("kind") != "app" or not c or not s.get("width") or not c.get("width_dp"):
            continue
        cid, w, h = c["id"], s["width"], s.get("height") or 0
        k = w / c["width_dp"]  # px per dp on this device
        wide = c["width_dp"] >= EXPANDED_DP
        els = [e for e in s.get("elements") or [] if e.get("bounds") and e.get("status") != "blocked"]
        title = s.get("title") or s["id"]

        if (win := window(run, s)) and (
            win[2] - win[0] < w * LETTERBOX or (h and win[3] - win[1] < h * LETTERBOX)
        ):
            ww, wh = round((win[2] - win[0]) / k), round((win[3] - win[1]) / k)
            _hit(
                found,
                "letterboxed",
                cid,
                s,
                item=f"{title}: app window {ww}×{wh} dp on a {c['width_dp']}×{c['height_dp']} dp display",
            )
        if c["width_dp"] >= MEDIUM_DP and "bottom_nav" in (s.get("patterns") or []):
            nav = next((e for e in els if e.get("kind") == "nav"), None)
            _hit(found, "bottom-nav-expanded", cid, s, nav, item=title)
        if wide and "list" in (s.get("patterns") or []):
            items = [e for e in els if e.get("kind") == "list_item"]
            if items and min(e["bounds"][2] - e["bounds"][0] for e in items) >= w * 0.7:
                _hit(found, "single-pane-expanded", cid, s, items[0], item=title)
        for e in els:
            x1, y1, x2, y2 = e["bounds"]
            if wide and e.get("kind") in ("button", "input") and x2 - x1 >= w * STRETCH:
                _hit(
                    found,
                    "stretched-controls",
                    cid,
                    s,
                    e,
                    item=f"{title}: {_label(e)} {round((x2 - x1) / k)} dp wide",
                )
            if e.get("kind") in ACTIONS and (x1 < -2 or y1 < -2 or x2 > w + 2 or (h and y2 > h + 2)):
                _hit(found, "clipped-after-resize", cid, s, e, item=f"{title}: {_label(e)}")

    # Cross-size: a control on the phone screen with no counterpart on the matched screen at this size.
    for base_id, per in (data.get("matches") or {}).items():
        base = by_id.get(base_id)
        for cid, m in per.items():
            other = by_id.get(m.get("screen"))
            if not base or not other or cid not in conds:
                continue
            there = {_label(e).lower() for e in other.get("elements") or []}
            gone = [
                e
                for e in base.get("elements") or []
                if e.get("kind") in ("button", "input", "toggle", "tab")
                and _label(e)
                and _label(e).lower() not in there
            ]
            for e in gone:
                _hit(
                    found,
                    "controls-missing-at-size",
                    cid,
                    other,
                    item=f"{base.get('title') or base_id}: {_label(e)}",
                )
    return found


def _describe(c: dict) -> str:
    size = f"{c.get('width_dp')}×{c.get('height_dp')} dp, {c.get('window_class') or '?'}"
    where = " · ".join(x for x in (c.get("device"), c.get("posture")) if x)
    return f"{where} ({size})" if where else size


def add_sizes(run: Path, audit: dict) -> dict:
    """`with_sizes` for a run or canvas folder; the audit as it was when no crawl in it used a device profile."""
    data = json.loads((Path(run) / "map.json").read_text())
    return with_sizes(audit, data, load_rules(), Path(run)) if conditions(data) else audit


def with_sizes(audit: dict, data: dict, cat: dict, run: Path | None = None) -> dict:
    """The audit with the size findings of the canvas's device runs added (and its status, score, summary redone)."""
    conds = conditions(data)
    rules = {r["id"]: r for r in cat["rules"]}
    static = [f for f in audit["findings"] if rules.get(f["id"].split("::")[1], {}).get("detect") == "static"]
    findings = list(static)
    for (rid, cid), hit in sorted(check(data, run).items()):
        r, c = rules[rid], conds[cid]
        f = {
            "id": f"adaptive::{rid}::{cid}",
            "severity": r["severity"],
            "title": f"{r['title']} · {c.get('profile') or cid}",
            "detail": f"On {_describe(c)}: " + (r.get("why") or r["title"]),
            "fix": r.get("fix"),
            "platform": r["platform"] if r["platform"] != "any" else None,
            "category": {"ready": "Tier 3 · adaptive ready", "optimized": "Tier 2 · adaptive optimized",
                         "differentiated": "Tier 1 · adaptive differentiated", "hig": "Apple HIG"}[r["tier"]],
            "tier": r["tier"],
            "condition": cid,
            "refs": [cat["sources"][k] for k in r["refs"]],
            "screen": hit["screens"][0],
            "screens": hit["screens"],
        }  # fmt: skip
        if r.get("official_id"):
            f["official_id"] = r["official_id"]
        if hit["items"]:
            f["items"] = hit["items"]
        if hit["elements"]:
            f["elements"] = hit["elements"]
        findings.append(f)
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order[f["severity"]], f["id"]))
    n = {s: sum(f["severity"] == s for f in findings) for s in order}
    status = audit["status"] if not conds and audit["status"] == "not_run" else (
        "fail" if n["error"] else "warn" if n["warning"] else "pass")  # fmt: skip
    ran = ", ".join(_describe(c) for c in conds.values())
    out = {**audit, "findings": findings, "status": status}
    if status in ("fail", "warn", "pass"):
        out["status_label"] = {
            "fail": "Not adaptive",
            "warn": "Needs work on large screens",
            "pass": "No issues found",
        }[status]
    out["score"] = max(0, 100 - 20 * n["error"] - 8 * n["warning"])
    out["summary"] = (
        f"{n['error']} errors and {n['warning']} warnings; sizes checked on {ran}."
        if conds
        else audit["summary"]
    )
    out["metrics"] = [
        m if m["label"] != "size checks" else
        {"label": "size checks", "value": len(conds) and f"{len(conds)} device{'s' if len(conds) != 1 else ''}" or "not run",
         "hint": ran or "needs a crawl per device profile", **({} if conds else {"tone": "info"})}
        for m in audit["metrics"]
    ]  # fmt: skip
    return out
