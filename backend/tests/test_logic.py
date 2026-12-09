from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.schedule import build_timeline, next_briefing, run_end, segment_at
from app.settings import Settings, defaults
from app.wear import advise

TZ = ZoneInfo("Europe/Vienna")
S = Settings.model_validate(defaults())
MON = datetime(2026, 11, 16, tzinfo=TZ)  # a Monday


def mode(at, overrides=None, messages=(), settings=S):
    return segment_at(build_timeline(settings, overrides or {}, list(messages), at), at)["mode"]


def test_default_day():
    assert mode(MON.replace(hour=3)) == "off"
    assert mode(MON.replace(hour=6, minute=40)) == "ambient"
    assert mode(MON.replace(hour=7)) == "briefing"
    assert mode(MON.replace(hour=12)) == "ambient"
    assert mode(MON.replace(hour=18, minute=30)) == "briefing"
    assert mode(MON.replace(hour=23, minute=30)) == "off"
    saturday = MON + timedelta(days=5)
    assert mode(saturday.replace(hour=7)) == "ambient"       # morning window is weekdays only
    assert mode(saturday.replace(hour=18, minute=30)) == "briefing"


def test_timeline_is_contiguous():
    t = build_timeline(S, {}, [], MON.replace(hour=5))
    assert all(a["end"] == b["start"] for a, b in zip(t, t[1:]))
    assert all(a["mode"] != b["mode"] or a["ref"] != b["ref"] for a, b in zip(t, t[1:]))


def test_back_button_and_hide_today():
    at = MON.replace(hour=7)
    assert mode(at, {"art_until": MON.replace(hour=8, minute=30).isoformat()}) == "ambient"
    assert mode(MON.replace(hour=18, minute=30), {"art_until": MON.replace(hour=8, minute=30).isoformat()}) == "briefing"
    hidden = {"hide_date": "2026-11-16"}
    assert mode(at, hidden) == "ambient" and mode(MON.replace(hour=18, minute=30), hidden) == "ambient"
    assert mode(at + timedelta(days=1), hidden) == "briefing"


def test_show_now_beats_quiet_hours():
    at = MON.replace(hour=2)
    assert mode(at, {"show_until": (at + timedelta(minutes=15)).isoformat()}) == "briefing"


def test_pinned_briefing_lasts_until_further_notice():
    at = MON.replace(hour=12)
    t = build_timeline(S, {"pinned": True}, [], at)
    assert len(t) == 1 and t[0]["mode"] == "briefing"            # through quiet hours, the whole 48 hours
    assert mode(MON.replace(hour=2) + timedelta(days=1), {"pinned": True}) == "briefing"


def test_alerts_only_when_enabled_and_in_hours():
    def msg(at):
        return {"id": "m1", "priority": "high", "created_at": at.isoformat(), "show_from": None,
                "expires_at": (at + timedelta(hours=5)).isoformat(), "dismissed_at": None}
    noon = MON.replace(hour=12)
    assert mode(noon + timedelta(minutes=2), messages=[msg(noon)]) == "ambient"
    on = S.model_copy(update={"alerts": S.alerts.model_copy(update={"enabled": True})})
    assert mode(noon + timedelta(minutes=2), messages=[msg(noon)], settings=on) == "alert"
    assert mode(noon + timedelta(minutes=20), messages=[msg(noon)], settings=on) == "ambient"
    late = MON.replace(hour=22, minute=30)
    assert mode(late + timedelta(minutes=2), messages=[msg(late)], settings=on) == "ambient"
    # guests in the room: no message interrupts the art
    guests = on.model_copy(update={"guest_mode": True})
    assert mode(noon + timedelta(minutes=2), messages=[msg(noon)], settings=guests) == "ambient"


def rows(feels, rain_at=None, gust=10, uv=1):
    return [{"t": datetime(2026, 11, 16, h), "feels": feels, "rain": 80 if rain_at is not None and h >= rain_at else 5,
             "gust": gust, "uv": uv} for h in range(24)]


def test_wear_bands_and_additions():
    at = MON.replace(hour=7)
    assert advise(S, rows(-3), at, at.date(), None)["text"] == "Winter coat, hat, scarf and gloves."
    assert advise(S, rows(5), at, at.date(), None)["icons"] == ["coat", "scarf"]
    assert advise(S, rows(12), at, at.date(), None)["text"].startswith("Light jacket")
    assert advise(S, rows(25), at, at.date(), None)["text"] == "Light clothes."
    wet = advise(S, rows(5, rain_at=16), at, at.date(), None)
    assert wet["text"] == "Warm coat and scarf. Take an umbrella after 16:00." and "umbrella" in wet["icons"]
    assert advise(S, rows(5, rain_at=0), at, at.date(), None)["text"].endswith("Take an umbrella.")
    full = advise(S, rows(25, rain_at=0, gust=50, uv=8), at, at.date(), None)
    assert len(full["icons"]) == 5 and "Windproof layer" in full["text"]


def test_a_short_briefing_that_runs_into_a_window_reads_as_one():
    at = MON.replace(hour=17, minute=53)
    t = build_timeline(S, {"show_until": MON.replace(hour=18, minute=8).isoformat()}, [], at)
    assert run_end(t, at) == MON.replace(hour=19).isoformat()        # 15 minutes, then the evening window
    assert next_briefing(t, at)["start"] == (MON + timedelta(days=1)).replace(hour=6, minute=45).isoformat()
    noon = MON.replace(hour=12)
    t = build_timeline(S, {}, [], noon)
    assert next_briefing(t, noon)["start"] == MON.replace(hour=18).isoformat()


def test_a_data_folder_it_cannot_write_says_how_to_fix_it(tmp_path):
    import os, sqlite3, pytest
    from app.store import Store
    db = tmp_path / "frame.db"
    sqlite3.connect(db).execute("CREATE TABLE x (a)")
    os.chmod(db, 0o444); os.chmod(tmp_path, 0o555)
    try:
        with pytest.raises(SystemExit) as e:
            Store(str(db))
        assert "chown -R" in str(e.value) and str(tmp_path) in str(e.value)
    finally:
        os.chmod(tmp_path, 0o755); os.chmod(db, 0o644)


def test_a_tv_request_never_waits_on_a_calendar_fetch():
    import asyncio
    from app import calendars
    from app.settings import Settings
    cache = calendars.CalendarCache()
    s = Settings(**{**defaults(), "calendars": [{"id": "c1", "name": "Home", "url": "https://example.org/c.ics"}]})
    ical = calendars.icalendar.Calendar.from_ical(
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Dentist\r\n"
        b"DTSTART:20261116T100000Z\r\nDTEND:20261116T110000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    cache.cache["https://example.org/c.ics"] = (0.0, ical)          # long expired
    fetched = []

    async def slow_fetch(url, fresh=False):
        fetched.append(url)
        return ical
    cache._fetch = slow_fetch
    start = MON.replace(hour=0)
    events = asyncio.run(cache.events(s, start, start + timedelta(days=1)))
    assert [e["title"] for e in events] == ["Dentist"] and fetched == []   # the last copy, at once
    asyncio.run(cache.events(s, start, start + timedelta(days=1), refresh=True))
    assert fetched == ["https://example.org/c.ics"]                        # the background refresh fetches


def test_demo_events_keep_their_times():
    from app.calendars import demo_events
    events = {}
    for e in demo_events(MON.date(), TZ):
        events.setdefault(e["title"], e)   # first day of each
    assert not events["Team weekly"]["all_day"]
    assert events["Team weekly"]["start"] == MON.replace(hour=9, minute=30)
    assert not events["Concert"]["all_day"]
    assert events["Flight to Geneva"]["all_day"]
