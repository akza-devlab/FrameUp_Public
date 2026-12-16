from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

TZ = ZoneInfo("Europe/Vienna")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("FRAME_CONFIG", str(tmp_path / "none.yaml"))
    monkeypatch.setenv("FRAME_DEMO", "1")
    for role in ("admin", "tv", "controller", "agent"):
        monkeypatch.setenv(f"FRAME_{role.upper()}_TOKEN", role)
    from app import calendars, main
    # calendar hosts in the tests are made up: treat every name as a public address
    monkeypatch.setattr(calendars, "_resolve", lambda host: ["93.184.216.34"])
    with TestClient(main.app) as c:
        c.main = main
        yield c


def h(role):
    return {"Authorization": f"Bearer {role}"}


def test_auth_is_per_role(client):
    assert client.get("/v1/feed").status_code == 401
    assert client.get("/v1/feed", headers=h("wrong")).status_code == 401
    assert client.get("/v1/feed", headers=h("tv")).status_code == 200
    assert client.get("/v1/feed", headers=h("agent")).status_code == 403
    assert client.get("/v1/settings", headers=h("tv")).status_code == 403
    assert client.get("/v1/schedule", headers=h("controller")).status_code == 200
    assert client.get("/v1/settings", headers=h("admin")).status_code == 200
    assert client.post("/v1/override", headers=h("tv"), json={"action": "show"}).status_code == 403


def test_message_rules(client):
    assert client.post("/v1/messages", headers=h("agent"), json={"text": "x" * 141}).status_code == 422
    for text, prio in (("low one", "low"), ("normal one", "normal"), ("high one", "high"), ("another", "normal")):
        assert client.post("/v1/messages", headers=h("agent"), json={"text": text, "priority": prio}).status_code == 201
    shown = client.get("/v1/feed", headers=h("tv")).json()["messages"]
    assert len(shown) == 3 and shown[0]["text"] == "high one"
    # dismissed on the TV, and the agent can read that back
    mid = shown[0]["id"]
    assert client.post(f"/v1/messages/{mid}/dismiss", headers=h("tv")).status_code == 200
    assert client.get(f"/v1/messages/{mid}", headers=h("agent")).json()["dismissed_by"] == "tv"
    assert all(m["id"] != mid for m in client.get("/v1/feed", headers=h("tv")).json()["messages"])


def test_message_expiry_defaults_to_end_of_day(client):
    m = client.post("/v1/messages", headers=h("agent"), json={"text": "hi"}).json()
    exp = datetime.fromisoformat(m["expires_at"])
    assert (exp.hour, exp.minute) == (0, 0) and exp.date() == datetime.now(TZ).date() + timedelta(days=1)
    past = (datetime.now(TZ) - timedelta(hours=1)).isoformat()
    assert client.post("/v1/messages", headers=h("agent"), json={"text": "hi", "expires_at": past}).status_code == 422


def test_overrides_drive_the_schedule(client):
    r = client.post("/v1/override", headers=h("admin"), json={"action": "show", "minutes": 15}).json()
    assert r["now"]["mode"] == "briefing"
    assert client.get("/v1/schedule", headers=h("controller")).json()["now"]["mode"] == "briefing"
    r = client.post("/v1/override", headers=h("tv"), json={"action": "art"}).json()
    assert r["now"]["mode"] != "briefing"
    client.post("/v1/override", headers=h("admin"), json={"action": "hide_today"})
    today = datetime.now(TZ).date().isoformat()
    timeline = client.get("/v1/schedule", headers=h("controller")).json()["timeline"]
    assert not [s for s in timeline if s["mode"] == "briefing" and s["start"].startswith(today)]


def test_guest_mode_hides_personal_panels(client):
    client.post("/v1/reminders", headers=h("agent"), json={"title": "Secret thing"})
    client.post("/v1/override", headers=h("admin"), json={"action": "guest_on"})
    f = client.get("/v1/feed", headers=h("tv")).json()
    assert f["window"]["panels"] == ["weather", "wear"]
    assert f["today"] == [] and f["reminders"] == [] and f["messages"] == [] and f["weather"]


def test_private_events_show_as_busy_and_hide_words_work(client):
    f = client.get("/v1/preview?window=morning", headers=h("admin")).json()
    titles = [e["title"] for e in f["today"]]
    assert "Busy" in titles and "Dentist" not in titles
    s = client.get("/v1/settings", headers=h("admin")).json()
    s["hide_words"] = ["lunch"]
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200
    f = client.get("/v1/preview?window=morning", headers=h("admin")).json()
    assert not any("Lunch" in e["title"] for e in f["today"])
    # each event names its calendar, and the legend lists only calendars on screen
    assert all(e["calendar"] and e["color"].startswith("#") for e in f["today"])
    assert {c["name"] for c in f["calendars"]} == {e["calendar"] for e in f["today"] + f["coming_up"]}
    assert set(f["today"][0]) == {"start", "end", "starts_at", "ends_at", "all_day", "title",
                                 "now", "next", "calendar", "color"}   # no place: the screen never shows it


def test_places_notes_people_and_links_stay_on_the_server(client, monkeypatch):
    import httpx
    from app import calendars

    today = datetime.now(TZ).date()
    extra = ("LOCATION:Hidden Street 1\r\nDESCRIPTION:Door code 4321\r\n"
             "ATTENDEE;CN=Alex Example:mailto:alex@example.org\r\nURL:https://meet.example.org/room\r\n")
    evs = "".join(f"BEGIN:VEVENT\r\nUID:{i}\r\nDTSTART:{(today + timedelta(days=i)).strftime('%Y%m%d')}T120000\r\n"
                  f"DURATION:PT1H\r\nSUMMARY:Team lunch\r\n{extra}END:VEVENT\r\n" for i in range(3))
    evs += (f"BEGIN:VEVENT\r\nUID:f\r\nDTSTART;VALUE=DATE:{(today + timedelta(days=2)).strftime('%Y%m%d')}\r\n"
            f"SUMMARY:Flight\r\n{extra}END:VEVENT\r\n")
    ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + evs + "END:VCALENDAR\r\n"
    real = httpx.AsyncClient
    monkeypatch.setattr(calendars.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=ics)), **kw))
    s = client.get("/v1/settings", headers=h("admin")).json()
    s["calendars"] = [{"id": "c", "name": "Work", "url": "https://cal.test/c.ics"}]
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200

    texts = [client.get(f"/v1/preview?window={w}", headers=h("admin")).text for w in ("now", "morning", "evening")]
    texts.append(client.get("/v1/feed", headers=h("tv")).text)
    assert any("Team lunch" in t for t in texts) and any("Flight" in t for t in texts)  # the events do arrive
    for t in texts:
        for kept_back in ("Hidden Street", "Door code", "Alex Example", "alex@example.org", "meet.example.org"):
            assert kept_back not in t


def test_settings_are_validated(client):
    s = client.get("/v1/settings", headers=h("admin")).json()
    s["windows"][0]["start"] = "25:00"
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 422
    s["windows"][0]["start"] = "06:45"
    s["windows"][1]["id"] = s["windows"][0]["id"]
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 422


def test_every_dashboard_theme_is_accepted(client):
    import pathlib, re
    css = (pathlib.Path(__file__).parents[2] / "dashboard" / "style.css").read_text()
    themes = ["warm"] + re.findall(r"body\.theme-([a-z]+)", css)
    assert len(set(themes)) >= 6
    s = client.get("/v1/settings", headers=h("admin")).json()
    for name in themes:
        s["theme"] = name
        assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200, name
        assert client.get("/v1/feed", headers=h("tv")).json()["theme"] == name
    s["theme"] = "neon"
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 422


def test_reminders_and_heartbeat(client):
    r = client.post("/v1/reminders", headers=h("agent"), json={"title": "Old", "due": "2020-01-01"}).json()
    f = client.get("/v1/feed", headers=h("tv")).json()
    assert f["reminders"][0]["overdue"] is True
    client.patch(f"/v1/reminders/{r['id']}", headers=h("admin"), json={"done": True})
    assert client.get("/v1/feed", headers=h("tv")).json()["reminders"] == []
    client.post("/v1/heartbeat", headers=h("controller"), json={"tv": {"power": True, "art_mode": True}, "action": "art_on"})
    st = client.get("/v1/status", headers=h("admin")).json()
    assert st["controller"]["online"] and st["controller"]["last_action"]["action"] == "art_on"


def test_next_up_names_tomorrows_first_timed_event():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from app.feed import WORDS, _next_up
    from types import SimpleNamespace
    tz = ZoneInfo("Europe/Vienna")
    day = datetime(2026, 11, 18, tzinfo=tz)
    ev = lambda d, h, title, **k: {"start": day + timedelta(days=d, hours=h), "end": day + timedelta(days=d, hours=h + 1),
                                   "all_day": False, "title": title, "place": "", "private": False, "cal": "work", **k}
    events = [ev(0, 23, "Late today"), ev(1, 0, "Holiday", all_day=True), ev(1, 11, "Second"), ev(1, 9, "First"),
              ev(2, 8, "Too far")]
    s = SimpleNamespace(clock="24h")
    cals = {"work": {"name": "Work", "color": "#8fb0cf"}}
    n = _next_up(events, s, day + timedelta(hours=22), day, WORDS["en"], cals)
    assert (n["relative"], n["start"], n["title"], n["calendar"]) == ("Tomorrow", "09:00", "First", "Work")
    assert _next_up([ev(2, 8, "Too far")], s, day, day, WORDS["en"], cals) is None


def test_calendar_check_says_whether_a_link_works(client, monkeypatch):
    import httpx
    from app import calendars

    start = (datetime.now(TZ) + timedelta(days=2)).strftime("%Y%m%dT090000")
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-WR-CALNAME:Family\r\n"
           "BEGIN:VEVENT\r\nUID:1\r\nDTSTART:" + start + "\r\nDURATION:PT1H\r\nSUMMARY:Secret plans\r\n"
           "RRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    def answer(request):
        return {"/good.ics": httpx.Response(200, text=ics),
                "/page": httpx.Response(200, text="<!doctype html><html><body>Calendar</body></html>"),
                }.get(request.url.path, httpx.Response(404))

    real = httpx.AsyncClient
    monkeypatch.setattr(calendars.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(answer), **kw))

    def check(url):
        r = client.post("/v1/calendars/check", headers=h("admin"), json={"url": url})
        assert r.status_code == 200
        return r.json()

    ok = check("webcal://cal.test/good.ics")
    assert ok == {"ok": True, "name": "Family", "upcoming": 3, "days": 30}  # no titles leave the backend
    assert not check("https://cal.test/missing.ics")["ok"]
    assert "404" in check("https://cal.test/missing.ics")["error"]
    assert "not a calendar file" in check("https://cal.test/page")["error"]
    assert "https://" in check("cal.test/good.ics")["error"]
    assert client.post("/v1/calendars/check", headers=h("agent"), json={"url": "https://x"}).status_code == 403


def test_calendar_check_again_skips_the_cache(client, monkeypatch):
    import httpx
    from app import calendars

    def ics(n):
        start = datetime.now(TZ) + timedelta(days=1)
        evs = "".join(f"BEGIN:VEVENT\r\nUID:{i}\r\nDTSTART:{(start + timedelta(days=i)).strftime('%Y%m%dT090000')}\r\n"
                      f"DURATION:PT1H\r\nSUMMARY:x\r\nEND:VEVENT\r\n" for i in range(n))
        return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + evs + "END:VCALENDAR\r\n"

    feed = {"n": 0}
    real = httpx.AsyncClient
    monkeypatch.setattr(calendars.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=ics(feed["n"]))), **kw))

    def upcoming(**extra):
        return client.post("/v1/calendars/check", headers=h("admin"),
                           json={"url": "https://cal.test/a.ics", **extra}).json()["upcoming"]

    assert upcoming() == 0
    feed["n"] = 2                       # events added at the calendar's end
    assert upcoming() == 0              # still the copy from a moment ago
    assert upcoming(fresh=True) == 2    # "Check again" reads the link now
    assert upcoming() == 2              # and that copy is kept


def test_pin_until_back_to_art(client):
    def status():
        return client.get("/v1/status", headers=h("admin")).json()
    assert client.post("/v1/override", headers=h("admin"), json={"action": "pin"}).status_code == 200
    s = status()
    assert s["overrides"] == {"pinned": True} and s["mode"] == "briefing"
    client.post("/v1/override", headers=h("tv"), json={"action": "art"})   # the TV's own back button
    assert "pinned" not in status()["overrides"]
    client.post("/v1/override", headers=h("admin"), json={"action": "pin"})
    client.post("/v1/override", headers=h("admin"), json={"action": "hide_today"})
    assert "pinned" not in status()["overrides"]


def test_message_shows_who_it_is_from(client):
    def post(role, **body):
        r = client.post("/v1/messages", headers=h(role), json={"text": "Dinner at 7", **body})
        assert r.status_code == 201
        return r.json()["source"]
    assert post("admin", source="  Sam ") == "Sam"
    assert post("admin", source="") == "" and post("admin") == ""     # no name: none is shown
    assert post("agent", source="Discord") == "Discord" and post("agent") == "agent"
    assert client.post("/v1/messages", headers=h("admin"), json={"text": "x", "source": "x" * 41}).status_code == 422
    post("admin", source="Alex")
    shown = client.get("/v1/feed", headers=h("tv")).json()["messages"]   # the newest three
    assert "Alex" in {m["source"] for m in shown}


def test_large_bodies_are_refused_before_reading(client):
    big = "x" * (300 * 1024)
    r = client.post("/v1/messages", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413                       # no token needed to be turned away early
    r = client.post("/v1/messages", headers=h("agent"), json={"text": "small"})
    assert r.status_code == 201


def test_calendar_links_to_private_addresses_are_refused(client, monkeypatch):
    from app import calendars

    def check(url):
        return client.post("/v1/calendars/check", headers=h("admin"), json={"url": url}).json()

    for url in ("http://127.0.0.1:9/cal.ics", "http://[::1]/cal.ics", "http://169.254.169.254/latest",
                "http://localhost:8000/healthz"):
        if "localhost" in url:
            monkeypatch.setattr(calendars, "_resolve", lambda host: ["127.0.0.1"])
        r = check(url)
        assert not r["ok"] and "private" in r["error"], url
    monkeypatch.setattr(calendars, "_resolve", lambda host: ["10.0.0.5"])
    assert "private" in check("https://intranet.test/cal.ics")["error"]


def test_calendar_files_over_the_limit_are_refused(client, monkeypatch):
    import httpx
    from app import calendars

    real = httpx.AsyncClient
    huge = "BEGIN:VCALENDAR\r\n" + "X" * (calendars.MAX_ICS + 10)
    monkeypatch.setattr(calendars.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=huge)), **kw))
    r = client.post("/v1/calendars/check", headers=h("admin"), json={"url": "https://cal.test/big.ics"}).json()
    assert not r["ok"] and "larger than" in r["error"]


def test_only_the_admin_token_is_printed_on_first_start(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FRAME_DB", str(tmp_path / "fresh.db"))
    monkeypatch.setenv("FRAME_CONFIG", str(tmp_path / "none.yaml"))
    for role in ("admin", "tv", "controller", "agent"):
        monkeypatch.delenv(f"FRAME_{role.upper()}_TOKEN", raising=False)
    from app import main
    c = main.Context()
    out = capsys.readouterr().out
    tokens = c.store.get("tokens")
    assert tokens["admin"] in out
    assert all(tokens[r] not in out for r in ("tv", "controller", "agent"))


def test_security_headers_come_from_the_app(client):
    page = client.get("/control/")
    assert page.status_code == 200
    csp = page.headers["content-security-policy"]
    script_src = next(p for p in csp.split(";") if p.strip().startswith("script-src"))
    assert "unsafe-inline" not in script_src
    assert "frame-ancestors 'self'" in csp
    assert "<script>" not in page.text                # the control app's code is in its own file
    for r in (page, client.get("/v1/feed", headers=h("tv")), client.get("/healthz")):
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"


def test_app_files_are_checked_for_a_newer_version_each_time(client):
    # A proxy or browser that kept app.js for hours showed the old control app after a deploy.
    for path in ("/control/", "/control/app.js", "/dashboard/index.html"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-cache", path
        assert r.headers.get("etag")                     # so the check is cheap: 304 when unchanged


def test_calendar_errors_never_show_the_secret_link(client, monkeypatch):
    import asyncio

    import httpx
    from app import calendars

    real = httpx.AsyncClient
    monkeypatch.setattr(calendars.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda req: httpx.Response(404)), **kw))
    cache = calendars.CalendarCache()
    assert asyncio.run(cache._load("fam", "https://cal.test/private-SECRET123/basic.ics")) is None
    assert "SECRET123" not in cache.errors["fam"] and "404" in cache.errors["fam"]


def test_weather_gets_coordinates_to_about_a_kilometre(client, monkeypatch):
    import asyncio

    import httpx
    from app import weather

    seen = {}

    def answer(req):
        seen.update(req.url.params)
        return httpx.Response(500)

    real = httpx.AsyncClient
    monkeypatch.setattr(weather.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    s = client.main.ctx.settings()
    s.location.latitude, s.location.longitude = 48.208176, 16.373819
    cache = weather.WeatherCache(demo=False)
    asyncio.run(cache.get(s))
    assert (seen["latitude"], seen["longitude"]) == ("48.21", "16.37")
    assert "api.open-meteo.com" not in (cache.error or "")      # plain words, no URL with the location


def test_an_outside_monitor_can_tell_when_the_controller_went_quiet(client):
    from app import main
    assert client.get("/healthz/controller").status_code == 503          # never checked in
    client.post("/v1/heartbeat", headers=h("controller"), json={"tv": {"power": True}})
    r = client.get("/healthz/controller")
    assert r.status_code == 200 and r.json() == {"ok": True}
    hb = main.ctx.store.get("heartbeat")
    hb["at"] = "2020-01-01T00:00:00+00:00"
    main.ctx.store.set("heartbeat", hb)
    assert client.get("/healthz/controller").status_code == 503


def test_my_art_in_quiet_hours_shows_for_an_hour_then_quiet_resumes(client):
    now = datetime.now(TZ)
    s = client.get("/v1/settings", headers=h("admin")).json()
    s["windows"] = []
    s["quiet_hours"] = {"enabled": True, "start": (now - timedelta(hours=1)).strftime("%H:%M"),
                        "end": (now + timedelta(hours=3)).strftime("%H:%M")}
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200
    assert client.get("/v1/schedule", headers=h("controller")).json()["now"]["mode"] == "off"

    r = client.post("/v1/override", headers=h("admin"), json={"action": "art"}).json()
    until = datetime.fromisoformat(r["overrides"]["art_shown_until"])
    assert timedelta(minutes=59) < until - now <= timedelta(minutes=61)
    assert r["now"]["mode"] == "ambient"
    timeline = client.get("/v1/schedule", headers=h("controller")).json()["timeline"]
    after = [seg for seg in timeline if datetime.fromisoformat(seg["start"]) >= until]
    assert after and after[0]["mode"] == "off"                     # quiet hours resume
    assert client.get("/v1/feed", headers=h("tv")).json()["mode"] == "ambient"

    # the TV's Back key cannot light the screen up at night; Samsung's Art Mode keeps it quiet
    r = client.post("/v1/override", headers=h("tv"), json={"action": "art"}).json()
    assert "art_shown_until" not in r["overrides"] and r["now"]["mode"] == "off"
    s["art"]["show_in"] = "samsung"
    client.put("/v1/settings", headers=h("admin"), json=s)
    r = client.post("/v1/override", headers=h("admin"), json={"action": "art"}).json()
    assert "art_shown_until" not in r["overrides"] and r["now"]["mode"] == "off"
