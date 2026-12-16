"""Turns windows, quiet hours, alerts and overrides into one flat timeline.

The timeline is a list of back-to-back segments, each with exactly one mode,
so the controller only has to find the segment that contains "now". It can
keep following a cached copy when the internet is down.
"""
from datetime import date, datetime, time, timedelta

from .settings import PANELS, Settings

# "art": the owner asked for their art during quiet hours; it beats "off" but not a briefing.
RANK = {"ambient": 0, "off": 1, "art": 1.5, "briefing": 2, "alert": 3, "manual": 4}


def parse_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _at(day: date, hhmm: str, tz) -> datetime:
    h, m = hhmm.split(":")
    return datetime.combine(day, time(int(h), int(m)), tzinfo=tz)


def _span(day: date, start: str, end: str, tz) -> tuple[datetime, datetime]:
    s, e = _at(day, start, tz), _at(day, end, tz)
    if e <= s:  # crosses midnight
        e = _at(day + timedelta(days=1), end, tz)
    return s, e


def window_spans(settings: Settings, t0: datetime, t1: datetime):
    """Every occurrence of every enabled window that touches [t0, t1)."""
    tz = t0.tzinfo
    day = t0.date() - timedelta(days=1)
    while day <= t1.date():
        for w in settings.windows:
            if w.enabled and day.weekday() in w.days:
                s, e = _span(day, w.start, w.end, tz)
                if e > t0 and s < t1:
                    yield w, s, e
        day += timedelta(days=1)


def active_messages(messages: list[dict], now: datetime) -> list[dict]:
    out = []
    for m in messages:
        if m.get("dismissed_at"):
            continue
        if parse_iso(m.get("show_from")) and parse_iso(m["show_from"]) > now:
            continue
        if parse_iso(m["expires_at"]) <= now:
            continue
        out.append(m)
    order = {"high": 0, "normal": 1, "low": 2}
    out.sort(key=lambda m: m["created_at"], reverse=True)
    out.sort(key=lambda m: order[m["priority"]])
    return out


def build_timeline(settings: Settings, overrides: dict, messages: list[dict],
                   now: datetime, hours: int = 48) -> list[dict]:
    tz = now.tzinfo
    t0, t1 = now - timedelta(minutes=1), now + timedelta(hours=hours)
    hide_date = overrides.get("hide_date")
    art_until = parse_iso(overrides.get("art_until"))
    show_until = parse_iso(overrides.get("show_until"))
    art_shown_until = parse_iso(overrides.get("art_shown_until"))
    cands: list[tuple[datetime, datetime, str, str | None]] = []

    for w, s, e in window_spans(settings, t0, t1):
        if hide_date and s.date().isoformat() == hide_date:
            continue
        if art_until and s < art_until:
            if e <= art_until:
                continue
            s = art_until
        cands.append((s, e, "briefing", w.id))

    if settings.quiet_hours.enabled:
        day = t0.date() - timedelta(days=1)
        while day <= t1.date():
            s, e = _span(day, settings.quiet_hours.start, settings.quiet_hours.end, tz)
            cands.append((s, e, "off", None))
            day += timedelta(days=1)

    if settings.alerts.enabled and not settings.guest_mode:   # guests in the room: nothing interrupts
        for m in messages:
            if m["priority"] != "high" or m.get("dismissed_at"):
                continue
            s = parse_iso(m.get("show_from")) or parse_iso(m["created_at"])
            s = s.astimezone(tz)
            lo, hi = _span(s.date(), settings.alerts.start, settings.alerts.end, tz)
            if not (lo <= s < hi):
                continue
            e = min(s + timedelta(minutes=settings.alerts.minutes), parse_iso(m["expires_at"]).astimezone(tz), hi)
            cands.append((s, e, "alert", m["id"]))

    if art_shown_until and art_shown_until > t0:
        cands.append((t0, art_shown_until.astimezone(tz), "art", None))
    if show_until and show_until > t0:
        cands.append((t0, show_until.astimezone(tz), "manual", "manual"))
    if overrides.get("pinned"):  # until further notice: the whole timeline
        cands.append((t0, t1, "manual", "manual"))

    points = {t0, t1}
    for s, e, _, _ in cands:
        points.update(p for p in (s, e) if t0 < p < t1)
    ordered = sorted(points)

    timeline: list[dict] = []
    for a, b in zip(ordered, ordered[1:]):
        mode, ref = "ambient", None
        for s, e, m, r in cands:
            if s <= a and e >= b and RANK[m] > RANK[mode]:
                mode, ref = m, r
        shown = {"manual": "briefing", "art": "ambient"}.get(mode, mode)
        if timeline and timeline[-1]["mode"] == shown and timeline[-1]["ref"] == ref:
            timeline[-1]["end"] = b.isoformat()
        else:
            timeline.append({"start": a.isoformat(), "end": b.isoformat(), "mode": shown, "ref": ref})
    return timeline


def segment_at(timeline: list[dict], now: datetime) -> dict | None:
    for seg in timeline:
        if parse_iso(seg["start"]) <= now < parse_iso(seg["end"]):
            return seg
    return None


def run_end(timeline: list[dict], now: datetime) -> str | None:
    """When the screen next changes: back-to-back segments showing the same mode (a short
    briefing running into a window, say) read as one."""
    seg = segment_at(timeline, now)
    if not seg:
        return None
    end = seg["end"]
    for nxt in timeline[timeline.index(seg) + 1:]:
        if nxt["mode"] != seg["mode"] or nxt["start"] != end:
            break
        end = nxt["end"]
    return end


def next_briefing(timeline: list[dict], now: datetime) -> dict | None:
    """The next briefing that starts after whatever is on screen now."""
    seg = segment_at(timeline, now)
    after = parse_iso(run_end(timeline, now)) if seg and seg["mode"] == "briefing" else now
    return next((s for s in timeline if s["mode"] == "briefing"
                 and parse_iso(s["start"]) >= after and parse_iso(s["start"]) > now), None)


def window_context(settings: Settings, timeline: list[dict], now: datetime,
                   window_id: str | None = None) -> dict:
    """Which window the screen is showing (or would show next) and for which day."""
    all_panels = {"id": "manual", "name": "", "panels": list(PANELS), "day_offset": 0, "ends_at": None}
    by_id = {w.id: w for w in settings.windows}

    def from_window(w, ends_at=None, at=None):
        return {"id": w.id, "name": w.name, "panels": list(w.panels),
                "day_offset": w.day_offset, "ends_at": ends_at, "at": at}

    if window_id:
        w = by_id.get(window_id)
        if not w:
            return all_panels
        tz = now.tzinfo
        for day_shift in range(0, 8):  # next occurrence, for previews
            day = now.date() + timedelta(days=day_shift)
            if day.weekday() in w.days:
                s, e = _span(day, w.start, w.end, tz)
                if e > now:
                    return from_window(w, e.isoformat(), max(s, now).isoformat())
        return from_window(w)

    seg = segment_at(timeline, now)
    if seg and seg["mode"] == "briefing":
        if seg["ref"] in by_id:
            return from_window(by_id[seg["ref"]], seg["end"])
        return {**all_panels, "ends_at": seg["end"]}
    if seg and seg["mode"] == "alert":
        return {**all_panels, "id": "alert", "ends_at": seg["end"], "alert_message": seg["ref"]}
    return all_panels
