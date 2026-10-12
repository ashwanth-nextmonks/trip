"""Deterministic, human-readable diff between two itinerary versions."""

from __future__ import annotations

from typing import Any

from .content import BookingView, Itinerary, Stop


def _time_label(s: Stop) -> str:
    if s.planned_local_time is None:
        return "no time"
    approx = "~" if s.time_qualifier == "approx" else ""
    zone = s.planned_tz or "zone unknown"
    return f"{approx}{s.planned_local_time} ({zone})"


def diff_itineraries(before: Itinerary, after: Itinerary, bookings: list[BookingView]) -> dict[str, Any]:
    changes: list[dict[str, Any]] = []
    lines: list[str] = []
    b_loc = {s.stop_key: (d.date, i, s) for d in before.days for i, s in enumerate(d.stops)}
    a_loc = {s.stop_key: (d.date, i, s) for d in after.days for i, s in enumerate(d.stops)}
    booking_by_id = {b.id: b for b in bookings}

    for d_before, d_after in zip(before.days, after.days, strict=False):
        day = f"Day {d_after.day_index} ({d_after.date.isoformat()})"
        day_lines: list[str] = []
        for s in d_before.stops:
            if s.stop_key not in a_loc:
                changes.append({"type": "removed", "stop_key": s.stop_key, "day": str(d_before.date)})
                day_lines.append(f"removed {s.place_name}")
            elif a_loc[s.stop_key][0] != d_before.date:
                to = a_loc[s.stop_key][0]
                changes.append({"type": "moved_day", "stop_key": s.stop_key, "from": str(d_before.date), "to": str(to)})
                day_lines.append(f"moved {s.place_name} to {to.isoformat()}")
        for s in d_after.stops:
            if s.stop_key not in b_loc:
                changes.append({"type": "added", "stop_key": s.stop_key, "day": str(d_after.date)})
                day_lines.append(f"added {s.place_name} (unverified)")
            elif b_loc[s.stop_key][0] != d_after.date:
                day_lines.append(f"received {s.place_name} from {b_loc[s.stop_key][0].isoformat()}")
            else:
                old = b_loc[s.stop_key][2]
                if (old.planned_local_time, old.time_qualifier, old.planned_tz) != (
                    s.planned_local_time,
                    s.time_qualifier,
                    s.planned_tz,
                ):
                    changes.append({"type": "time", "stop_key": s.stop_key})
                    day_lines.append(f"{s.place_name}: {_time_label(old)} → {_time_label(s)}")
                if old.duration_min != s.duration_min:
                    changes.append({"type": "duration", "stop_key": s.stop_key})
                    day_lines.append(
                        f"{s.place_name}: duration {old.duration_min or 'unknown'} → {s.duration_min or 'unknown'} min"
                    )
                if old.note != s.note:
                    changes.append({"type": "stop_note", "stop_key": s.stop_key})
                    day_lines.append(f"{s.place_name}: note changed")
        kept_before = [
            s.stop_key for s in d_before.stops if s.stop_key in a_loc and a_loc[s.stop_key][0] == d_before.date
        ]
        kept_after = [s.stop_key for s in d_after.stops if s.stop_key in b_loc and b_loc[s.stop_key][0] == d_after.date]
        if kept_before != kept_after:
            changes.append({"type": "reordered", "day": str(d_after.date)})
            names = {s.stop_key: s.place_name for s in d_after.stops}
            day_lines.append("new order: " + " → ".join(names[k] for k in kept_after))
        if d_before.overnight != d_after.overnight:
            changes.append({"type": "overnight", "day": str(d_after.date)})
            day_lines.append(
                f"overnight {d_before.overnight.label or 'unspecified'} → {d_after.overnight.label or 'unspecified'}"
            )
        if d_before.note != d_after.note:
            changes.append({"type": "day_note", "day": str(d_after.date)})
            day_lines.append("day note changed")
        if d_before.booking_ids != d_after.booking_ids:
            changes.append({"type": "bookings_changed", "day": str(d_after.date)})
            day_lines.append("FIXED TIMES CHANGED — this version cannot be published")
        if day_lines:
            for b in d_after.booking_ids:
                if b in booking_by_id and b in d_before.booking_ids:
                    bk = booking_by_id[b]
                    approx = "~" if bk.time_qualifier == "approx" else ""
                    time = f"{approx}{bk.planned_local_time}" if bk.planned_local_time else "time unknown"
                    zone = bk.planned_tz or "zone unknown"
                    day_lines.append(f"unchanged fixed time (user-declared): {time} ({zone}) {bk.label}")
            lines.append(f"{day}: " + "; ".join(day_lines))
    if not lines:
        lines.append("No changes.")
    return {"lines": lines, "changes": changes}
