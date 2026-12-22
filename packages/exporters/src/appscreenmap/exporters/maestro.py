"""Maestro flows from map.json: one flow per screen that replays its recorded path and checks it arrived."""

from __future__ import annotations

import json
import re

from appscreenmap.core.config import placeholders


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _regex_literal(s: str) -> str:
    """Maestro matches text selectors as regex; escape so labels match literally."""
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", s)


def _target(selector: dict, width: int, height: int) -> str:
    if selector.get("id"):
        return "{ id: " + _q(selector["id"]) + " }"
    if selector.get("text"):
        return _q(_regex_literal(selector["text"]))
    if selector.get("desc"):
        return _q(_regex_literal(selector["desc"]))
    x, y = selector.get("point", [0, 0])
    return "{ point: " + _q(f"{round(100 * x / max(width, 1))}%,{round(100 * y / max(height, 1))}%") + " }"


def _visible(selector: dict) -> str | None:
    if selector.get("id"):
        return "{ id: " + _q(selector["id"]) + " }"
    if selector.get("text"):
        return "{ text: " + _q(_regex_literal(selector["text"])) + " }"
    return None


def _names(el: dict) -> list[str]:
    """The texts that name an element: its own, or the ones inside it (joined with " / " by the analyzer)."""
    label = el.get("label") or ""
    if el.get("text") or el.get("desc") or el.get("hint"):
        return [label]
    return [p for p in label.split(" / ") if p and p != el.get("rid")]


def _cut(el: dict, name: str) -> bool:
    """Whether a text may be only the start of the real one: the analyzer cuts a label at 80 characters."""
    return len(el.get("label") or "") >= 80 and name == _names(el)[-1]


def _shares(other: dict, el: dict, name: str) -> bool:
    """Whether another element has this text too, or could have it when either label was cut."""
    a = name.removesuffix(" /").strip().lower()
    for n in _names(other):
        b = n.removesuffix(" /").strip().lower()
        if a == b or (_cut(el, name) and b.startswith(a)) or (_cut(other, n) and a.startswith(b)):
            return True
    return False


def _repeated(step: dict, screen: dict) -> tuple[str | None, bool]:
    """A selector for a step whose id is on several elements, and whether the id repeats at all.

    Maestro taps the first match, so an id shared by the rows of a list needs the row's own text too."""
    rid = step["selector"].get("id")
    els = [
        e for e in screen.get("elements", []) if rid and e.get("rid") == rid and e.get("action") != "scroll"
    ]
    el = next((e for e in els if e.get("key") == step.get("key")), None)
    if el is None:
        return None, False
    # A node that also takes a long press is listed twice, once per action: that is not a repeat.
    node = (el.get("label"), el.get("bounds"))
    others = [e for e in els if e is not el and (e.get("label"), e.get("bounds")) != node]
    if not others:
        return None, False
    names = _names(el)
    # One text only this row has beats all of them, best a whole one without digits ("5 min ago" changes).
    unique = [n for n in names if not any(_shares(o, el, n) for o in others)]
    pick = [min(unique, key=lambda n: (_cut(el, n), any(c.isdigit() for c in n)))] if unique else names
    if not names or any(all(_shares(o, el, n) for n in pick) for o in others):
        return None, True
    if el.get("text") or el.get("desc") or el.get("hint"):
        return "{ id: " + _q(rid) + ", text: " + _q(_part(el, names, pick[0])) + " }", True
    inside = ", ".join("{ text: " + _q(_part(el, names, n)) + " }" for n in pick)
    return "{ id: " + _q(rid) + ", containsDescendants: [" + inside + "] }", True


def _part(el: dict, names: list[str], name: str) -> str:
    """The regex for one text of a label. The label may have been cut, or split inside a text with a " / "."""
    rx = _regex_literal(name)
    if _cut(el, name):
        rx = _regex_literal(name.removesuffix(" /")) + ".*"
    elif len(names) > 1 and name != names[-1]:
        rx += "( / .*)?"
    return ("(.* / )?" if name != names[0] else "") + rx


def _swipe(screen: dict, width: int, height: int) -> str:
    """One scroll down, over the same distance as the crawler's."""
    lists = (
        e for e in screen.get("elements", []) if e.get("action") == "scroll" and e.get("direction") == "up"
    )
    x1, y1, x2, y2 = next((e["bounds"] for e in lists if e.get("bounds")), [0, 0, width, height])
    pad = (y2 - y1) * 0.2
    x = round(50 * (x1 + x2) / max(width, 1))
    start = round(100 * min(y2 - pad, height * 0.8) / max(height, 1))
    end = round(100 * max(y1 + pad, height * 0.2) / max(height, 1))
    return f'- swipe: {{ start: "{x}%,{start}%", end: "{x}%,{end}%", duration: 600 }}'


def _assertion(screen: dict) -> str | None:
    """Pick something on the target screen that identifies it."""
    els = screen.get("elements", [])
    title = screen.get("title") or ""
    for e in els:
        if e.get("text") == title and title:
            return "- assertVisible: " + _q(_regex_literal(title))
    for e in els:
        if e.get("rid") and e.get("kind") not in ("list_item", "back") and e.get("action") != "scroll":
            return "- assertVisible: { id: " + _q(e["rid"]) + " }"
    if title:
        return "- assertVisible: " + _q(_regex_literal(title))
    return None


def maestro_flow(data: dict, screen: dict) -> str:
    app = data["run"]["app"]
    w, h = data["run"]["device"]["width"], data["run"]["device"]["height"]
    screens = {s["id"]: s for s in data["screens"]}
    lines = [
        f"# AppScreenMap: reach {screen['id']} — {screen.get('title', '')}",
        f"# Generated from run {data['run']['id']}",
        f"appId: {app['package']}",
        "---",
        "- launchApp:",
        "    stopApp: true",
    ]

    def autofill(sid: str):
        for f in screens.get(sid, {}).get("autofill", []):
            lines.append("- tapOn: " + _target(f["selector"], w, h))
            lines.append("- inputText: " + _q(f["value"]))

    path_screens = [step["screen"] for step in screen.get("reach_path", [])]
    secrets = sorted(
        {
            n
            for sid in path_screens
            for f in screens.get(sid, {}).get("autofill", [])
            for n in placeholders(f["value"])
        }
    )
    if secrets:
        lines.insert(2, "# Needs: maestro test " + " ".join(f"-e {n}=…" for n in secrets))

    for step in screen.get("reach_path", []):
        autofill(step["screen"])
        lines.append(f"# on {step['screen']}: {step['action']} '{step['label']}'")
        sel = step["selector"]
        if step["action"] == "back":
            lines.append("- back")
            continue
        row, repeats = _repeated(step, screens.get(step["screen"], {}))
        if repeats and not row and sel.get("point"):
            sel = {"point": sel["point"]}  # nothing names it: tap where the crawl tapped
            # Scrolling until the id shows would stop at the first row, so repeat the crawl's own swipes.
            for _ in range(step.get("scroll_depth") or 0):
                lines.append(_swipe(screens.get(step["screen"], {}), w, h))
        elif step.get("scroll_depth") and (vis := row or _visible(sel)):
            lines.append("- scrollUntilVisible:")
            lines.append(f"    element: {vis}")
            lines.append("    direction: DOWN")
        cmd = "longPressOn" if step["action"] == "long_click" else "tapOn"
        lines.append(f"- {cmd}: " + (row or _target(sel, w, h)))
    if a := _assertion(screen):
        lines.append(a)
    lines.append(f"- takeScreenshot: {screen['id']}")
    return "\n".join(lines) + "\n"
