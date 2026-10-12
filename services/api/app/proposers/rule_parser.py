"""Deterministic natural-language command parser. Never guesses: no match or ambiguity -> zero ops.

Supported commands (case-insensitive; separate several with ';' or new lines):
  remove|skip|drop <place> [from day N]
  add <place> to day N [after <place>]
  move <place> to day N [after <place>]
  move <place> before|after <place>
  set <place> time [~]HH:MM
  clear <place> time
  note <place>: <text>
  note day N: <text>
  overnight day N: <label>
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..engine.content import Itinerary, Stop

PARSER_VERSION = "rule-parser-1"

COMMANDS = [
    "remove|skip|drop <place> [from day N]",
    "add <place> to day N [after <place>]",
    "move <place> to day N [after <place>]",
    "move <place> before|after <place>",
    "set <place> time [~]HH:MM",
    "clear <place> time",
    "note <place>: <text>",
    "note day N: <text>",
    "overnight day N: <label>",
]


@dataclass
class ParseResult:
    ops: list[dict[str, Any]] = field(default_factory=list)
    status: str = "parsed"  # parsed | unparsed | ambiguous | not_found
    messages: list[str] = field(default_factory=list)


class _Stop(Exception):
    def __init__(self, status: str, message: str) -> None:
        self.status, self.message = status, message


def _day_date(it: Itinerary, n: str) -> str:
    idx = int(n)
    for d in it.days:
        if d.day_index == idx:
            return d.date.isoformat()
    raise _Stop("not_found", f"There is no day {idx} in this trip.")


def _find(it: Itinerary, name: str, day: str | None = None) -> Stop:
    q = name.strip().strip("'\"").lower()
    pool = [s for d in it.days if day is None or d.date.isoformat() == day for s in d.stops]
    exact = [s for s in pool if s.place_name.lower() == q]
    if len(exact) == 1:
        return exact[0]
    candidates = exact or [s for s in pool if q and q in s.place_name.lower()]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise _Stop("not_found", f"No stop matches '{name.strip()}'.")
    names = "; ".join(f"{s.place_name} [{s.stop_key}]" for s in candidates)
    raise _Stop("ambiguous", f"'{name.strip()}' matches several stops: {names}. Be more specific.")


R = re.IGNORECASE
PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(?:remove|skip|drop)\s+(?P<p>.+?)(?:\s+from\s+day\s+(?P<d>\d+))?$", R), "remove"),
    (re.compile(r"^add\s+(?P<p>.+?)\s+to\s+day\s+(?P<d>\d+)(?:\s+after\s+(?P<a>.+))?$", R), "add"),
    (re.compile(r"^move\s+(?P<p>.+?)\s+to\s+day\s+(?P<d>\d+)(?:\s+after\s+(?P<a>.+))?$", R), "move_day"),
    (re.compile(r"^move\s+(?P<p>.+?)\s+(?P<w>before|after)\s+(?P<a>.+)$", R), "move_rel"),
    (re.compile(r"^set\s+(?P<p>.+?)\s+time\s+(?P<q>~)?(?P<t>([01]?\d|2[0-3]):[0-5]\d)$", R), "set_time"),
    (re.compile(r"^clear\s+(?P<p>.+?)\s+time$", R), "clear_time"),
    (re.compile(r"^note\s+day\s+(?P<d>\d+)\s*:\s*(?P<x>.+)$", R), "note_day"),
    (re.compile(r"^note\s+(?P<p>.+?)\s*:\s*(?P<x>.+)$", R), "note_stop"),
    (re.compile(r"^overnight\s+day\s+(?P<d>\d+)\s*:\s*(?P<x>.+)$", R), "overnight"),
]


def _one(it: Itinerary, text: str) -> list[dict[str, Any]]:
    for pattern, kind in PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        g = m.groupdict()
        if kind == "remove":
            day = _day_date(it, g["d"]) if g["d"] else None
            return [{"op": "remove_stop", "stop_key": _find(it, g["p"], day).stop_key}]
        if kind == "add":
            day = _day_date(it, g["d"])
            after = _find(it, g["a"], day).stop_key if g["a"] else None
            return [{"op": "add_stop", "day_date": day, "place_name": g["p"].strip(), "after_stop_key": after}]
        if kind == "move_day":
            day = _day_date(it, g["d"])
            after = _find(it, g["a"], day).stop_key if g["a"] else None
            return [
                {"op": "move_stop", "stop_key": _find(it, g["p"]).stop_key, "to_day_date": day, "after_stop_key": after}
            ]
        if kind == "move_rel":
            stop = _find(it, g["p"])
            home = next(d for d in it.days if any(s.stop_key == stop.stop_key for s in d.stops))
            anchor = _find(it, g["a"], home.date.isoformat())
            if anchor.stop_key == stop.stop_key:
                raise _Stop("unparsed", "A stop cannot be moved relative to itself.")
            keys = [s.stop_key for s in home.stops if s.stop_key != stop.stop_key]
            pos = keys.index(anchor.stop_key) + (1 if g["w"].lower() == "after" else 0)
            keys.insert(pos, stop.stop_key)
            return [{"op": "reorder_day", "day_date": home.date.isoformat(), "stop_keys": keys}]
        if kind == "set_time":
            hh, mm = g["t"].split(":")
            return [
                {
                    "op": "set_time",
                    "stop_key": _find(it, g["p"]).stop_key,
                    "planned_local_time": f"{int(hh):02d}:{mm}",
                    "time_qualifier": "approx" if g["q"] else "exact",
                }
            ]
        if kind == "clear_time":
            return [{"op": "set_time", "stop_key": _find(it, g["p"]).stop_key, "planned_local_time": None}]
        if kind == "note_day":
            return [{"op": "set_note", "day_date": _day_date(it, g["d"]), "text": g["x"].strip()}]
        if kind == "note_stop":
            return [{"op": "set_note", "stop_key": _find(it, g["p"]).stop_key, "text": g["x"].strip()}]
        if kind == "overnight":
            return [{"op": "set_overnight", "day_date": _day_date(it, g["d"]), "label": g["x"].strip()}]
    raise _Stop("unparsed", f"Not a supported command: '{text}'.")


def parse(it: Itinerary, text: str) -> ParseResult:
    parts = [p.strip().rstrip(".") for p in re.split(r"[;\n]+", text) if p.strip()]
    if not parts:
        return ParseResult(status="unparsed", messages=["Empty request."])
    ops: list[dict[str, Any]] = []
    for part in parts:
        try:
            ops += _one(it, part)
        except _Stop as stop:
            # All-or-nothing: a partially understood request yields no ops at all.
            return ParseResult(status=stop.status, messages=[stop.message])
    return ParseResult(ops=ops, status="parsed", messages=[f"Understood {len(parts)} command(s)."])
