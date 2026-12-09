"""Read-only calendar access through ICS links.

Google, iCloud, Microsoft 365, Fastmail and Nextcloud can all publish a
calendar as an ICS URL, so one code path covers them and no OAuth is needed.
Only start, end, title and the private flag ever leave this module.
"""
import asyncio
import ipaddress
import socket
import time as _time
from datetime import date, datetime, timedelta

import httpx
import icalendar
import recurring_ical_events

from .settings import Settings

TTL = 5 * 60
MAX_ICS = 5 * 1024 * 1024   # a busy family calendar for years is well under 1 MB


class PrivateAddress(Exception):
    """A calendar link that points into the server's own network."""


class TooLarge(Exception):
    """A calendar file over MAX_ICS."""


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def _addresses(host: str) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        return _resolve(host)


async def _public_only(request: httpx.Request) -> None:
    """Refuse links (and redirects) to loopback, private, link-local and other non-public
    addresses, so a calendar link cannot be used to look inside the server's network."""
    host = request.url.host
    try:
        addrs = await asyncio.to_thread(_addresses, host)   # DNS must not stall the server
    except OSError as exc:
        raise httpx.ConnectError(str(exc), request=request) from exc
    if not addrs or any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
        raise PrivateAddress(host)

# Muted colours that sit well on the dark dashboard; calendars without their
# own colour take the next one in order.
PALETTE = ["#8fb0cf", "#e0b765", "#a8c293", "#d99a9a", "#b7a3d1", "#86bdb6"]

DEMO_CALENDARS = [("work", "Work"), ("home", "Home"), ("family", "Family")]


def colour_of(index: int, own: str = "") -> str:
    own = (own or "").strip()
    if len(own) == 7 and own.startswith("#"):
        return own
    return PALETTE[index % len(PALETTE)]


def legend(s: Settings, demo: bool = False) -> dict[str, dict]:
    """Calendar id -> {name, color} for every enabled calendar (or the demo ones)."""
    cals = [c for c in s.calendars if c.enabled]
    if demo and not cals:
        return {cid: {"name": name, "color": colour_of(i)} for i, (cid, name) in enumerate(DEMO_CALENDARS)}
    return {c.id: {"name": c.name, "color": colour_of(i, c.color)} for i, c in enumerate(cals)}


class CalendarCache:
    def __init__(self, demo: bool = False):
        self.demo = demo
        self.cache: dict[str, tuple[float, icalendar.Calendar]] = {}
        self.errors: dict[str, str] = {}

    async def _fetch(self, url: str, fresh: bool = False) -> icalendar.Calendar:
        """The calendar at url, from the cache when recent (unless fresh); raises when it cannot be read."""
        hit = self.cache.get(url)
        if hit and not fresh and _time.time() - hit[0] < TTL:
            return hit[1]
        body = bytearray()
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, max_redirects=5,
                                     event_hooks={"request": [_public_only]}) as client:
            async with client.stream("GET", url.replace("webcal://", "https://", 1)) as r:
                r.raise_for_status()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_ICS:
                        raise TooLarge(url)
        parsed = icalendar.Calendar.from_ical(bytes(body))
        self.cache[url] = (_time.time(), parsed)
        return parsed

    async def _load(self, cal_id: str, url: str, refresh: bool = True) -> icalendar.Calendar | None:
        hit = self.cache.get(url)
        if hit and not refresh:
            return hit[1]   # a request uses the last copy; the background loop keeps it fresh
        try:
            parsed = await self._fetch(url)
            self.errors.pop(cal_id, None)
            return parsed
        except Exception as exc:  # keep the last good copy
            self.errors[cal_id] = _plain_error(exc)   # never the link itself: it opens the calendar
            hit = self.cache.get(url)
            return hit[1] if hit else None

    async def check(self, url: str, now: datetime, days: int = 30, fresh: bool = False) -> dict:
        """Whether an ICS link can be read, for the control app: its own name and
        how many events fall in the next days, or what went wrong in plain words.
        No event details are returned. fresh skips the five-minute cache."""
        url = url.strip()
        if not url.lower().startswith(("https://", "http://", "webcal://")):
            return {"ok": False, "error": "The link should start with https:// or webcal://."}
        try:
            parsed = await self._fetch(url, fresh)
        except Exception as exc:
            return {"ok": False, "error": _plain_error(exc)}
        if parsed.name != "VCALENDAR":
            return {"ok": False, "error": "That link is not a calendar file (ICS)."}
        try:
            upcoming = sum(1 for _ in recurring_ical_events.of(parsed).between(now, now + timedelta(days=days)))
        except Exception:
            return {"ok": False, "error": "The calendar was read, but its events could not be understood."}
        return {"ok": True, "name": str(parsed.get("X-WR-CALNAME", "") or "")[:60],
                "upcoming": upcoming, "days": days}

    async def events(self, s: Settings, start: datetime, end: datetime, refresh: bool = False) -> list[dict]:
        """Events from the enabled calendars. Requests (refresh False) use the last copy and
        fetch only a calendar never read before; the background loop refreshes, all at once."""
        tz = start.tzinfo
        out: list[dict] = []
        cals = [c for c in s.calendars if c.enabled]
        loaded = await asyncio.gather(*(self._load(c.id, c.url, refresh) for c in cals))
        for cal, parsed in zip(cals, loaded):
            if parsed is None:
                continue
            for ev in recurring_ical_events.of(parsed).between(start, end):
                item = _convert(ev, tz)
                if item:
                    item["cal"] = cal.id
                    out.append(item)
        if self.demo and not any(c.enabled for c in s.calendars):
            out = demo_events(start.date(), tz)
        return _filter(out, s)


def _plain_error(exc: Exception) -> str:
    """A calendar fetch error in words someone pasting a link can act on."""
    if isinstance(exc, PrivateAddress):
        return "That link points to a private network address. Use the calendar's public ICS link."
    if isinstance(exc, TooLarge):
        return f"That calendar file is larger than {MAX_ICS // (1024 * 1024)} MB."
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403, 404, 410):
            return f"The calendar server refused the link ({code}). Copy the secret ICS address again; it may have been reset."
        return f"The calendar server answered with an error ({code}). Try again later."
    if isinstance(exc, httpx.TimeoutException):
        return "The calendar server did not answer in time."
    if isinstance(exc, (httpx.ConnectError, httpx.UnsupportedProtocol, httpx.InvalidURL)):
        return "The calendar server could not be reached. Check the link."
    if isinstance(exc, ValueError):
        return "That link is not a calendar file (ICS). Use the calendar's secret ICS address, not its web page."
    return "The calendar could not be read."


def _convert(ev, tz) -> dict | None:
    if str(ev.get("STATUS", "")).upper() == "CANCELLED":
        return None
    s = ev["DTSTART"].dt
    e = ev["DTEND"].dt if ev.get("DTEND") else None
    all_day = not isinstance(s, datetime)
    if all_day:
        e = e or s + timedelta(days=1)
        s = datetime.combine(s, datetime.min.time(), tzinfo=tz)
        e = datetime.combine(e, datetime.min.time(), tzinfo=tz)
    else:
        s = s.replace(tzinfo=tz) if s.tzinfo is None else s.astimezone(tz)
        e = e or s
        e = e.replace(tzinfo=tz) if e.tzinfo is None else e.astimezone(tz)
    return {
        "start": s, "end": e, "all_day": all_day,
        "title": str(ev.get("SUMMARY", "")).strip(),
        "private": str(ev.get("CLASS", "PUBLIC")).upper() in ("PRIVATE", "CONFIDENTIAL"),
    }


def _filter(events: list[dict], s: Settings) -> list[dict]:
    words = [w.lower() for w in s.hide_words if w.strip()]
    out = []
    for ev in events:
        if any(w in ev["title"].lower() for w in words):
            continue
        out.append(ev)
    out.sort(key=lambda ev: (ev["start"], not ev["all_day"]))
    return out


def demo_events(day: date, tz) -> list[dict]:
    def ev(d, h1, m1, h2, m2, title, all_day=False, private=False, cal="work"):
        base = day + timedelta(days=d)
        if all_day:
            s = datetime.combine(base, datetime.min.time(), tzinfo=tz)
            return {"start": s, "end": s + timedelta(days=1), "all_day": True,
                    "title": title, "private": private, "cal": cal}
        return {"start": datetime(base.year, base.month, base.day, h1, m1, tzinfo=tz),
                "end": datetime(base.year, base.month, base.day, h2, m2, tzinfo=tz),
                "all_day": False, "title": title, "private": private, "cal": cal}

    out = []
    for d in range(0, 2):
        out += [
            ev(d, 9, 30, 10, 30, "Team weekly"),
            ev(d, 12, 15, 13, 0, "Lunch with Mira", cal="home"),
            ev(d, 15, 0, 15, 45, "Dentist", private=True, cal="home"),
            ev(d, 19, 30, 21, 30, "Concert", cal="family"),
        ]
    out += [
        ev(2, 0, 0, 0, 0, "Flight to Geneva", all_day=True),
        ev(4, 0, 0, 0, 0, "Jonas's birthday", all_day=True, cal="family"),
        ev(6, 17, 0, 18, 0, "Tax deadline", cal="home"),
    ]
    return out
