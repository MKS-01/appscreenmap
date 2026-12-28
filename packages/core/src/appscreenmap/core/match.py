"""Pair a canvas's screens across conditions (phone vs tablet, folded vs unfolded): which screen is "the same screen"
at another size. The layout signature changes with the size, so the score uses what doesn't: the activity, the path
of labels from launch, resource ids and visible text. Below `THRESHOLD` a screen stays unmatched: "only at this size".
"""

from __future__ import annotations

WEIGHTS = {"activity": 0.25, "path": 0.25, "ids": 0.3, "text": 0.2}
THRESHOLD = 0.5
# System chrome every screen has: it would make any two screens look alike.
CHROME = {"statusBarBackground", "navigationBarBackground", "action_bar_root", "content", ""}


def _jaccard(a: set, b: set) -> float | None:
    """None when neither side has anything to compare, so that part doesn't count."""
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


def _ids(s: dict) -> set[str]:
    out = {t.split("|", 1)[1] for t in s.get("tokens") or [] if t.startswith("S:") and "|" in t}
    out |= {e["rid"].rsplit("/", 1)[-1] for e in s.get("elements") or [] if e.get("rid")}
    return out - CHROME


def _text(s: dict) -> set[str]:
    out = {t[2:] for t in s.get("tokens") or [] if t[:2] in ("T:", "D:")}
    out |= {(e.get("text") or e.get("desc") or "").lower() for e in s.get("elements") or []}
    return out - {""}


def _path(s: dict) -> tuple[str, ...]:
    return tuple((p.get("label") or p.get("key") or "").lower() for p in s.get("reach_path") or [])


def score(a: dict, b: dict) -> float:
    parts = {
        "activity": (1.0 if a.get("activity") == b.get("activity") else 0.0) if a.get("activity") and b.get("activity") else None,
        "path": None if not _path(a) and not _path(b) else 1.0 if _path(a) == _path(b) else _jaccard(set(_path(a)), set(_path(b))),
        "ids": _jaccard(_ids(a), _ids(b)),
        "text": _jaccard(_text(a), _text(b)),
    }  # fmt: skip
    used = {k: v for k, v in parts.items() if v is not None}
    if not used:
        return 0.0
    return round(sum(WEIGHTS[k] * v for k, v in used.items()) / sum(WEIGHTS[k] for k in used), 3)


def match(left: list[dict], right: list[dict], threshold: float = THRESHOLD) -> dict:
    """One-to-one pairs, best score first: {"pairs": {left id: (right id, score)}, "only_left": [...],
    "only_right": [...]}. Only app screens take part."""
    left = [s for s in left if s.get("kind", "app") == "app"]
    right = [s for s in right if s.get("kind", "app") == "app"]
    cands = sorted(
        ((score(a, b), a["id"], b["id"]) for a in left for b in right),
        key=lambda c: (-c[0], c[1], c[2]),
    )
    pairs, taken = {}, set()
    for sc, a, b in cands:
        if sc < threshold:
            break
        if a not in pairs and b not in taken:
            pairs[a] = (b, sc)
            taken.add(b)
    return {
        "pairs": pairs,
        "only_left": [s["id"] for s in left if s["id"] not in pairs],
        "only_right": [s["id"] for s in right if s["id"] not in taken],
    }
