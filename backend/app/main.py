"""Frame Ambient backend: one small API for the TV, the controller, the
control app and any agent that wants to put a message on the screen."""
import asyncio
import hashlib
import os
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import art
from .calendars import CalendarCache
from .feed import build_feed
from .guard import Guard
from .render import BriefingImage, content_key, dashboard_url
from .schedule import active_messages, build_timeline, next_briefing, parse_iso, run_end, segment_at
from .settings import Settings, defaults, initial_settings
from .store import Store
from .weather import WeatherCache

ROLES = ["admin", "tv", "controller", "agent"]
MAX_ART = 100
ROOT = Path(__file__).resolve().parents[2]


class Context:
    def __init__(self):
        self.store = Store(os.environ.get("FRAME_DB", "frame.db"))
        demo = os.environ.get("FRAME_DEMO", "") not in ("", "0")
        self.demo = demo
        self.weather = WeatherCache(demo)
        self.calendars = CalendarCache(demo)
        self.briefing = BriefingImage()
        if self.store.get("settings") is None:
            self.store.set("settings", initial_settings().model_dump())
        tokens = self.store.get("tokens", {})
        for role in ROLES:
            env = os.environ.get(f"FRAME_{role.upper()}_TOKEN")
            if env:
                tokens[role] = env
            elif role not in tokens:
                tokens[role] = secrets.token_urlsafe(24)
                if role == "admin":   # the only one needed to sign in; the others are shown there
                    print(f"[frame] generated admin token: {tokens[role]}  (sign in to the control app "
                          "with it; the other tokens are under Settings)", flush=True)
        self.store.set("tokens", tokens)

    def settings(self) -> Settings:
        return Settings.model_validate(self.store.get("settings"))

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.settings().location.timezone))

    def timeline(self, now: datetime) -> list[dict]:
        return build_timeline(self.settings(), self.store.get("overrides", {}),
                              self.store.list("messages"), now)


ctx: Context


async def _warm():
    """Keep the caches fresh so the TV never waits on a slow source."""
    while True:
        with suppress(Exception):
            now = ctx.now()
            await build_feed(ctx, now, refresh=True)
            ctx.store.prune("messages", 30)
            o = ctx.store.get("overrides", {})
            if o.get("hide_date") and o["hide_date"] < now.date().isoformat():
                o.pop("hide_date")
                ctx.store.set("overrides", o)
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_app):
    global ctx
    ctx = Context()
    task = asyncio.create_task(_warm())
    yield
    task.cancel()


app = FastAPI(title="Frame Ambient", version="1.0", lifespan=lifespan)
# The TV app runs from a file-like origin and authenticates with a bearer token, never cookies.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
# Outermost: turn big bodies away before anything parses them, and add the security headers.
app.add_middleware(Guard)


def allow(*roles: str):
    def check(authorization: str = Header(default="")) -> str:
        token = authorization.removeprefix("Bearer ").strip()
        if token:
            for role, value in ctx.store.get("tokens", {}).items():
                if secrets.compare_digest(token, value):
                    if role in roles or role == "admin":
                        return role
                    raise HTTPException(403, f"the {role} token cannot call this endpoint")
        raise HTTPException(401, "missing or unknown bearer token")
    return Depends(check)


# --- feed and schedule --------------------------------------------------
@app.get("/v1/feed")
async def feed(window: str | None = None, _=allow("tv")):
    return await build_feed(ctx, ctx.now(), window)


@app.get("/v1/preview")
async def preview(window: str | None = None, _=allow()):
    return await build_feed(ctx, ctx.now(), window)


@app.get("/v1/schedule")
def schedule(_=allow("controller")):
    now, s = ctx.now(), ctx.settings()
    timeline = ctx.timeline(now)
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "now": segment_at(timeline, now),
        "timeline": timeline,
        "art_fallback_minutes": s.art_fallback_minutes,
        "briefing_display": s.briefing_display,
        "art_display": s.art.show_in,
        "art_push_minutes": s.art_push_minutes,
        "quiet_hours": s.quiet_hours.model_dump(),
        "alerts_enabled": s.alerts.enabled,
        "overrides": ctx.store.get("overrides", {}),
    }


@app.get("/v1/briefing.png")
async def briefing_png(if_none_match: str | None = Header(default=None), _=allow("controller")):
    """The current briefing as a 3840x2160 picture (for "briefing as art"). The ETag changes
    only when what the screen shows changes; the same ETag back gets 304 and no drawing."""
    now = ctx.now()
    feed_now = await build_feed(ctx, now)
    key = content_key(feed_now)
    if if_none_match and if_none_match.strip('"') == key:
        return Response(status_code=304, headers={"ETag": f'"{key}"'})
    base = os.environ.get("FRAME_RENDER_URL", "http://127.0.0.1:8000")
    url = dashboard_url(base, ctx.store.get("tokens", {})["tv"])
    try:
        key, png = await ctx.briefing.get(feed_now, url)
    except Exception as exc:
        raise HTTPException(503, f"could not draw the briefing: {exc}")
    return Response(png, media_type="image/png", headers={"ETag": f'"{key}"', "Cache-Control": "no-store"})


# --- messages -----------------------------------------------------------
class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=140)
    priority: Literal["low", "normal", "high"] = "normal"
    show_from: datetime | None = None
    expires_at: datetime | None = None
    # who it is from, shown with the message ("Anna", "Discord"); empty shows no name
    source: str | None = Field(None, max_length=40)


@app.post("/v1/messages", status_code=201)
def post_message(body: MessageIn, role: str = allow("agent")):
    now = ctx.now()
    tz = now.tzinfo
    show = body.show_from.astimezone(tz) if body.show_from and body.show_from.tzinfo else \
        (body.show_from.replace(tzinfo=tz) if body.show_from else None)
    if body.expires_at:
        exp = body.expires_at.astimezone(tz) if body.expires_at.tzinfo else body.expires_at.replace(tzinfo=tz)
    else:  # end of the day it is first shown
        day = (show or now).date()
        exp = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    if exp <= (show or now):
        raise HTTPException(422, "expires_at must be after show_from (or now)")
    return ctx.store.add("messages", {
        "text": body.text.strip(), "priority": body.priority,
        "show_from": show.isoformat() if show else None, "expires_at": exp.isoformat(),
        "source": (body.source or "").strip() or ("agent" if role == "agent" else ""), "dismissed_at": None,
    }, "m")


@app.get("/v1/messages")
def list_messages(scope: Literal["active", "all"] = "active", _=allow("agent")):
    items = ctx.store.list("messages")
    return active_messages(items, ctx.now()) if scope == "active" else items


@app.get("/v1/messages/{message_id}")
def get_message(message_id: str, _=allow("agent")):
    doc = ctx.store.find("messages", message_id)
    if not doc:
        raise HTTPException(404, "no such message")
    return doc


@app.post("/v1/messages/{message_id}/dismiss")
def dismiss_message(message_id: str, role: str = allow("tv", "agent")):
    doc = ctx.store.patch("messages", message_id, {
        "dismissed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "dismissed_by": role})
    if not doc:
        raise HTTPException(404, "no such message")
    return doc


@app.delete("/v1/messages")
def clear_messages(_=allow()):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    n = 0
    for m in active_messages(ctx.store.list("messages"), ctx.now() + timedelta(days=3650)):
        ctx.store.patch("messages", m["id"], {"dismissed_at": stamp, "dismissed_by": "admin"})
        n += 1
    return {"dismissed": n}


# --- overrides ----------------------------------------------------------
ART_IN_QUIET = timedelta(hours=1)


class OverrideIn(BaseModel):
    # pin: show the briefing until someone goes back to art (or hides today)
    action: Literal["show", "pin", "art", "hide_today", "unhide", "guest_on", "guest_off", "clear"]
    minutes: int = Field(30, ge=1, le=240)


@app.post("/v1/override")
def override(body: OverrideIn, role: str = allow("tv", "agent")):
    if role == "tv" and body.action not in ("art", "hide_today"):
        raise HTTPException(403, "the TV may only go back to art or hide today")
    if role == "agent" and body.action not in ("guest_on", "guest_off"):
        raise HTTPException(403, "the agent may only switch guest mode")
    now = ctx.now()
    o = ctx.store.get("overrides", {})
    if body.action == "show":
        o = {"show_until": (now + timedelta(minutes=body.minutes)).isoformat(timespec="seconds")}
    elif body.action == "pin":
        o = {"pinned": True}
    elif body.action == "art":
        o.pop("show_until", None)
        o.pop("pinned", None)
        o.pop("art_shown_until", None)
        seg = segment_at(ctx.timeline(now), now)
        if seg and seg["mode"] == "briefing":
            o["art_until"] = seg["end"]
        # In quiet hours the TV goes to Samsung's Art Mode. Asking for your own art then shows
        # it for ART_IN_QUIET (at most until the quiet hours end), not all night.
        after = segment_at(build_timeline(ctx.settings(), o, ctx.store.list("messages"), now), now)
        if role == "admin" and after and after["mode"] == "off" and ctx.settings().art.show_in == "app":
            o["art_shown_until"] = min(now + ART_IN_QUIET, parse_iso(after["end"])).isoformat(timespec="seconds")
    elif body.action == "hide_today":
        o.pop("show_until", None)
        o.pop("pinned", None)
        o["hide_date"] = now.date().isoformat()
        o["art_until"] = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(),
                                          tzinfo=now.tzinfo).isoformat()
    elif body.action in ("unhide", "clear"):
        o = {}
    elif body.action in ("guest_on", "guest_off"):
        s = ctx.store.get("settings")
        s["guest_mode"] = body.action == "guest_on"
        ctx.store.set("settings", s)
    ctx.store.set("overrides", o)
    return {"overrides": o, "now": segment_at(ctx.timeline(now), now), "guest_mode": ctx.settings().guest_mode}


# --- settings -----------------------------------------------------------
@app.get("/v1/settings")
def get_settings(_=allow()):
    return ctx.settings()


@app.put("/v1/settings")
def put_settings(body: Settings, _=allow()):
    ids = [w.id for w in body.windows]
    if len(ids) != len(set(ids)):
        raise HTTPException(422, "window ids must be unique")
    data = body.model_dump()
    old = ctx.settings()
    # Switching language also switches the stock clothing lines, unless they were edited.
    if body.language != old.language and data["clothing"]["bands"] == defaults(old.language)["clothing"]["bands"]:
        data["clothing"]["bands"] = defaults(body.language)["clothing"]["bands"]
    ctx.store.set("settings", data)
    return ctx.settings()


class CalendarCheck(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    fresh: bool = False  # read the link again now instead of a copy up to five minutes old


@app.post("/v1/calendars/check")
async def check_calendar(body: CalendarCheck, _=allow()):
    """Reads an ICS link once, so the control app can show whether it works."""
    return await ctx.calendars.check(body.url, ctx.now(), fresh=body.fresh)


# --- art ------------------------------------------------------------------
EXT = {"image/jpeg": "jpg", "image/png": "png"}


def _art_dir() -> Path:
    folder = Path(os.environ.get("FRAME_ART_DIR") or Path(os.environ.get("FRAME_DB", "frame.db")).resolve().parent / "art")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _art_public(doc: dict) -> dict:
    return {**{k: doc[k] for k in ("id", "name", "content_type", "bytes", "width", "height", "sha256",
                                   "in_rotation", "created_at")}, "has_thumb": bool(doc.get("thumb"))}


def _art_file(doc: dict) -> Path:
    return _art_dir() / f"{doc['id']}.{EXT[doc['content_type']]}"


@app.post("/v1/art", status_code=201)
async def upload_art(request: Request, name: str = Query("", max_length=80), _=allow()):
    """The body is the image itself (JPEG or PNG). It is checked and rewritten without metadata."""
    try:
        content_type, data, width, height = art.clean_image(await request.body())
    except art.BadImage as exc:
        raise HTTPException(422, str(exc)) from exc
    if len(ctx.store.list("art")) >= MAX_ART:
        raise HTTPException(409, f"at most {MAX_ART} images; remove one first")
    doc = ctx.store.add("art", {
        "name": name.strip() or "Untitled", "content_type": content_type, "bytes": len(data),
        "width": width, "height": height, "sha256": hashlib.sha256(data).hexdigest(), "in_rotation": True,
    }, "a")
    try:
        _art_file(doc).write_bytes(data)
    except OSError:
        ctx.store.delete("art", doc["id"])      # no record without its file: the controller would fail on it for good
        raise
    return _art_public(doc)


@app.get("/v1/art")
def list_art(_=allow()):
    return [_art_public(d) for d in reversed(ctx.store.list("art"))]


class ArtPatch(BaseModel):
    in_rotation: bool | None = None
    name: str | None = Field(None, max_length=80)


@app.patch("/v1/art/{art_id}")
def patch_art(art_id: str, body: ArtPatch, _=allow()):
    doc = ctx.store.patch("art", art_id, body.model_dump(exclude_none=True))
    if not doc:
        raise HTTPException(404, "no such image")
    return _art_public(doc)


@app.delete("/v1/art/{art_id}", status_code=204)
def delete_art(art_id: str, _=allow()):
    doc = ctx.store.find("art", art_id)
    if not doc:
        raise HTTPException(404, "no such image")
    ctx.store.delete("art", art_id)
    _art_file(doc).unlink(missing_ok=True)
    _thumb_file(doc).unlink(missing_ok=True)


# Small copies for the control app's list, made on the phone when a picture is added (the
# backend has no image library to make them). Without one the control app shows the full picture.
MAX_THUMB = 200 * 1024


def _thumb_file(doc: dict) -> Path:
    return _art_dir() / f"{doc['id']}.thumb.jpg"


@app.put("/v1/art/{art_id}/thumb", status_code=204)
async def put_thumb(art_id: str, request: Request, _=allow()):
    doc = ctx.store.find("art", art_id)
    if not doc:
        raise HTTPException(404, "no such image")
    body = await request.body()
    if len(body) > MAX_THUMB:
        raise HTTPException(413, "a thumbnail is at most 200 KB")
    try:
        content_type, data, width, height = art.clean_image(body)
    except art.BadImage as exc:
        raise HTTPException(422, str(exc)) from exc
    if content_type != "image/jpeg" or max(width, height) > 1024:
        raise HTTPException(422, "a thumbnail is a JPEG of at most 1024 pixels a side")
    _thumb_file(doc).write_bytes(data)
    ctx.store.patch("art", art_id, {"thumb": True})


@app.get("/v1/art/{art_id}/thumb")
def get_thumb(art_id: str, _=allow()):
    doc = ctx.store.find("art", art_id)
    path = _thumb_file(doc) if doc and doc.get("thumb") else None
    if not path or not path.is_file():
        raise HTTPException(404, "no thumbnail")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/v1/art/current")
def current_art(_=allow("controller")):
    """Which image should be on the Frame now, and when that changes. `id` is null when nothing
    is in rotation or rotation is switched off."""
    s = ctx.settings().art
    chosen, until = art.current(ctx.store.list("art"), ctx.now(), s) if s.enabled else (None, None)
    if not chosen:
        return {"id": None}
    doc = ctx.store.find("art", chosen)
    return {**_art_public(doc), "until": until.isoformat(timespec="seconds"), "file": f"/v1/art/{chosen}/file"}


@app.get("/v1/art/{art_id}/file")
def art_file(art_id: str, _=allow("controller", "tv")):   # tv: the dashboard shows the pictures itself
    doc = ctx.store.find("art", art_id)
    path = _art_file(doc) if doc else None
    if not path or not path.is_file():
        raise HTTPException(404, "no such image")
    return FileResponse(path, media_type=doc["content_type"], headers={"Cache-Control": "private, max-age=86400"})


# --- reminders ----------------------------------------------------------
class ReminderIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    due: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class ReminderPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=80)
    due: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    done: bool | None = None


@app.get("/v1/reminders")
def list_reminders(include_done: bool = False, _=allow("agent")):
    items = ctx.store.list("reminders")
    items = items if include_done else [r for r in items if not r.get("done")]
    return sorted(items, key=lambda r: r["due"])


@app.post("/v1/reminders", status_code=201)
def add_reminder(body: ReminderIn, _=allow("agent")):
    return ctx.store.add("reminders", {
        "title": body.title.strip(), "due": body.due or ctx.now().date().isoformat(), "done": False}, "r")


@app.patch("/v1/reminders/{reminder_id}")
def patch_reminder(reminder_id: str, body: ReminderPatch, _=allow("agent")):
    doc = ctx.store.patch("reminders", reminder_id, body.model_dump(exclude_none=True))
    if not doc:
        raise HTTPException(404, "no such reminder")
    return doc


@app.delete("/v1/reminders/{reminder_id}", status_code=204)
def delete_reminder(reminder_id: str, _=allow("agent")):
    if not ctx.store.delete("reminders", reminder_id):
        raise HTTPException(404, "no such reminder")


# --- controller heartbeat and status -------------------------------------
class Heartbeat(BaseModel):
    tv: dict = {}
    action: str | None = None
    problem: str | None = None
    version: str | None = None


@app.post("/v1/heartbeat")
def heartbeat(body: Heartbeat, _=allow("controller")):
    data = body.model_dump()
    data["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if body.action:
        ctx.store.set("last_action", {"action": body.action, "at": data["at"]})
    ctx.store.set("heartbeat", data)
    return {"ok": True}


@app.get("/v1/status")
def status(_=allow()):
    now = ctx.now()
    hb = ctx.store.get("heartbeat")
    age = None
    if hb:
        age = int((datetime.now(timezone.utc) - parse_iso(hb["at"])).total_seconds())
    timeline = ctx.timeline(now)
    return {
        "time": now.isoformat(timespec="seconds"),
        "mode": (segment_at(timeline, now) or {}).get("mode", "ambient"),
        "segment": segment_at(timeline, now),
        "until": run_end(timeline, now),
        "next_briefing": next_briefing(timeline, now),
        "overrides": ctx.store.get("overrides", {}),
        "guest_mode": ctx.settings().guest_mode,
        "controller": {"online": age is not None and age < 180, "seconds_ago": age,
                       "heartbeat": hb, "last_action": ctx.store.get("last_action")},
        "weather": {"age_seconds": int(datetime.now().timestamp() - ctx.weather.fetched)
                    if ctx.weather.fetched else None, "error": ctx.weather.error},
        "calendar_errors": ctx.calendars.errors,
        "demo": ctx.demo,
    }


# --- tokens -------------------------------------------------------------
@app.get("/v1/tokens")
def tokens(_=allow()):
    return ctx.store.get("tokens", {})


@app.post("/v1/tokens/{role}/rotate")
def rotate(role: str, _=allow()):
    if role not in ROLES:
        raise HTTPException(404, "no such role")
    if os.environ.get(f"FRAME_{role.upper()}_TOKEN"):
        raise HTTPException(409, f"this token is set by FRAME_{role.upper()}_TOKEN; change it there")
    all_tokens = ctx.store.get("tokens", {})
    all_tokens[role] = secrets.token_urlsafe(24)
    ctx.store.set("tokens", all_tokens)
    return {role: all_tokens[role]}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/healthz/controller")
def healthz_controller():
    """For an outside uptime monitor: fails once the controller at home has been quiet for
    ten minutes (stopped, hung, or the home machine asleep). Says only yes or no."""
    hb = ctx.store.get("heartbeat")
    quiet = (datetime.now(timezone.utc) - parse_iso(hb["at"])).total_seconds() if hb else None
    if quiet is None or quiet > 600:
        return JSONResponse({"ok": False}, status_code=503)
    return {"ok": True}


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/control/")


for name in ("control", "dashboard"):
    folder = Path(os.environ.get(f"FRAME_{name.upper()}_DIR", ROOT / name))
    if folder.is_dir():
        app.mount(f"/{name}", StaticFiles(directory=folder, html=True), name=name)
