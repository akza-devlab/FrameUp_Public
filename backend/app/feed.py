"""Builds the one JSON document the TV reads.

Only what the screen needs is included: no descriptions, attendees or links.
"""
from datetime import date, datetime, timedelta

from . import art
from .calendars import legend
from .schedule import active_messages, build_timeline, parse_iso, segment_at, window_context
from .settings import Settings
from .wear import advise
from .weather import hourly_rows, weather_view

WORDS = {
    "en": {"busy": "Busy", "all_day": "All day", "today": "Today", "tomorrow": "Tomorrow",
           "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
           "short": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
           "months": ["January", "February", "March", "April", "May", "June", "July", "August",
                      "September", "October", "November", "December"]},
    "de": {"busy": "Beschäftigt", "all_day": "Ganztägig", "today": "Heute", "tomorrow": "Morgen",
           "days": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
           "short": ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"],
           "months": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
                      "September", "Oktober", "November", "Dezember"]},
}


def clock(dt: datetime, s: Settings) -> str:
    if s.clock == "12h":
        return dt.strftime("%I:%M %p").lstrip("0").lower()
    return dt.strftime("%H:%M")


def long_date(d: date, s: Settings) -> str:
    w = WORDS[s.language]
    if s.language == "de":
        return f"{w['days'][d.weekday()]}, {d.day}. {w['months'][d.month - 1]}"
    return f"{w['days'][d.weekday()]}, {d.day} {w['months'][d.month - 1]}"


async def build_feed(ctx, now: datetime, window_id: str | None = None, refresh: bool = False) -> dict:
    s: Settings = ctx.settings()
    w = WORDS[s.language]
    messages_all = ctx.store.list("messages")
    timeline = build_timeline(s, ctx.store.get("overrides", {}), messages_all, now)
    win = window_context(s, timeline, now, window_id)
    at = parse_iso(win.get("at")) or now  # previews look at the window's next start
    live = abs((at - now).total_seconds()) < 3600
    target = at.date() + timedelta(days=win["day_offset"])
    panels = [p for p in win["panels"] if not (s.guest_mode and p not in ("weather", "wear"))]
    seg = segment_at(timeline, now)

    feed: dict = {
        "generated_at": now.isoformat(timespec="seconds"),
        "utc_offset_minutes": int(now.utcoffset().total_seconds() // 60),
        "mode": seg["mode"] if seg else "ambient",
        "language": s.language, "clock": s.clock, "theme": s.theme,
        "location": s.location.name,
        "guest_mode": s.guest_mode,
        "stale_minutes": s.stale_minutes,
        "window": {"id": win["id"], "name": win["name"], "ends_at": win["ends_at"],
                   "day_offset": win["day_offset"], "panels": panels},
        "day": {"date": target.isoformat(), "label": long_date(target, s),
                "relative": w["tomorrow"] if win["day_offset"] else w["today"]},
        "weather": None, "wear": None, "today": [], "coming_up": [], "reminders": [], "calendars": [],
        "messages": [], "alert": None, "next_up": None,
        # Where art shows between briefings. With "app" the dashboard shows `art` itself.
        "art_display": s.art.show_in, "art_mat": s.art.mat, "art": None,
    }
    if s.art.show_in == "app":
        chosen, until = art.current(ctx.store.list("art"), now, s.art)
        if chosen:
            feed["art"] = {"id": chosen, "until": until.isoformat(timespec="seconds") if until else None}

    raw = await ctx.weather.get(s)
    if raw and ("weather" in panels or "wear" in panels):
        view = weather_view(raw, s, at, target, live)
        if "weather" in panels:
            feed["weather"] = view
        if "wear" in panels:
            feed["wear"] = advise(s, hourly_rows(raw), at, target, view["feels_like"])

    if "today" in panels or "upcoming" in panels:
        day_start = datetime.combine(target, datetime.min.time(), tzinfo=now.tzinfo)
        events = await ctx.calendars.events(s, day_start, day_start + timedelta(days=8), refresh)
        cals = legend(s, ctx.calendars.demo)
        if "today" in panels:
            feed["today"] = _today(events, s, at, target, day_start, w, cals)
            if target == at.date() and not any(e["next"] or e["now"] for e in feed["today"]):
                feed["next_up"] = _next_up(events, s, at, day_start, w, cals)
        if "upcoming" in panels:
            feed["coming_up"] = _coming_up(events, s, day_start, w, cals)
            feed["reminders"] = _reminders(ctx.store.list("reminders"), target)
        # Legend: only the calendars that actually appear on screen, in settings order.
        shown = {e["calendar"] for e in feed["today"] + feed["coming_up"] + [feed["next_up"] or {}] if e}
        feed["calendars"] = [c for c in cals.values() if c["name"] in shown]

    active = active_messages(messages_all, now)
    if "messages" in panels or win["id"] == "alert":
        feed["messages"] = [_msg(m) for m in active[:3]]
    if win["id"] == "alert":
        hit = next((m for m in active if m["id"] == win.get("alert_message")), None)
        feed["alert"] = _msg(hit) if hit else None
    return feed


def _msg(m: dict) -> dict:
    return {"id": m["id"], "text": m["text"], "priority": m["priority"],
            "source": m.get("source", ""), "expires_at": m["expires_at"],
            "created_at": m.get("show_from") or m.get("created_at")}


def _title(ev: dict, w: dict) -> str:
    return w["busy"] if ev["private"] else (ev["title"] or w["busy"])


def _cal(e: dict, cals: dict) -> dict:
    c = cals.get(e.get("cal", ""), {"name": "", "color": ""})
    return {"calendar": c["name"], "color": c["color"]}


def _today(events, s, at, target, day_start, w, cals) -> list[dict]:
    day_end = day_start + timedelta(days=1)
    rows = [e for e in events if e["start"] < day_end and e["end"] > day_start]
    if target == at.date():
        rows = [e for e in rows if e["all_day"] or e["end"] > at]
    rows.sort(key=lambda e: (not e["all_day"], e["start"]))
    rows = rows[:5]
    nxt = next((e for e in rows if not e["all_day"] and e["start"] > at), None)
    out = []
    for e in rows:
        title = _title(e, w)
        out.append({
            "start": w["all_day"] if e["all_day"] else clock(e["start"], s),
            "end": "" if e["all_day"] else clock(e["end"], s),
            "starts_at": None if e["all_day"] else e["start"].isoformat(),
            "ends_at": None if e["all_day"] else e["end"].isoformat(),
            "all_day": e["all_day"], "title": title,
            "now": (not e["all_day"]) and e["start"] <= at < e["end"],
            "next": e is nxt,
            **_cal(e, cals),
        })
    return out


def _next_up(events, s, at, day_start, w, cals) -> dict | None:
    """When nothing is left today: the first timed event of tomorrow, for the clock face."""
    lo, hi = day_start + timedelta(days=1), day_start + timedelta(days=2)
    rows = sorted((e for e in events if not e["all_day"] and lo <= e["start"] < hi), key=lambda e: e["start"])
    if not rows:
        return None
    title = _title(rows[0], w)
    e = rows[0]
    return {"relative": w["tomorrow"], "start": clock(e["start"], s), "title": title,
            "starts_at": e["start"].isoformat(), "ends_at": e["end"].isoformat(), **_cal(e, cals)}


def _coming_up(events, s, day_start, w, cals) -> list[dict]:
    keys = [k.lower() for k in s.key_words if k.strip()]
    lo = day_start + timedelta(days=1)
    out, seen = [], set()
    for e in events:
        if e["start"] < lo or e["private"]:
            continue
        if not (e["all_day"] or any(k in e["title"].lower() for k in keys)):
            continue
        key = (e["start"].date(), e["title"])
        if key in seen:
            continue
        seen.add(key)
        d = e["start"].date()
        out.append({"date": d.isoformat(), "label": f"{w['short'][d.weekday()]} {d.day}", "title": e["title"], **_cal(e, cals)})
    return out[:4]


def _reminders(reminders: list[dict], target: date) -> list[dict]:
    out = [
        {"id": r["id"], "title": r["title"], "due": r["due"], "overdue": r["due"] < target.isoformat()}
        for r in reminders
        if not r.get("done") and r["due"] <= target.isoformat()
    ]
    out.sort(key=lambda r: r["due"])
    return out[:4]
