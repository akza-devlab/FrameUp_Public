#!/usr/bin/env python3
"""Discord bridge for Frame Ambient.

Turns Discord posts into messages on the Frame dashboard. It listens in one
channel and offers a /frame slash command; both post to the backend's
POST /v1/messages with the agent token. Only users on an allow-list are
accepted, because anything posted appears on a screen in the living room.

    !high Leaving work late, start dinner without me until 20:00
    -> priority high, expires today at 20:00 (Europe/Vienna)
"""
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
import httpx
from discord import app_commands

MAX_TEXT = 140          # matches MessageIn.text in backend/app/main.py
SOURCE = "Discord"
log = logging.getLogger("frame.discord")


# --- config ---------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    discord_token: str
    backend: str
    agent_token: str
    allowed_users: frozenset[int]
    channel_id: int | None = None
    guild_id: int | None = None
    tz: ZoneInfo = ZoneInfo("Europe/Vienna")

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        missing = [k for k in ("DISCORD_TOKEN", "FRAME_BACKEND", "FRAME_AGENT_TOKEN", "DISCORD_ALLOWED_USERS")
                   if not env.get(k, "").strip()]
        if missing:
            raise SystemExit(f"missing environment variables: {', '.join(missing)}")
        try:
            users = frozenset(int(u) for u in re.split(r"[,\s]+", env["DISCORD_ALLOWED_USERS"].strip()) if u)
        except ValueError:
            raise SystemExit("DISCORD_ALLOWED_USERS must be Discord user IDs separated by commas")
        opt = lambda k: int(env[k]) if env.get(k, "").strip() else None  # noqa: E731
        return cls(
            discord_token=env["DISCORD_TOKEN"].strip(),
            backend=env["FRAME_BACKEND"].strip().rstrip("/"),
            agent_token=env["FRAME_AGENT_TOKEN"].strip(),
            allowed_users=users,
            channel_id=opt("DISCORD_CHANNEL_ID"),
            guild_id=opt("DISCORD_GUILD_ID"),
            tz=ZoneInfo(env.get("FRAME_TZ", "").strip() or "Europe/Vienna"),
        )


# --- parsing --------------------------------------------------------------
class ParseError(ValueError):
    pass


@dataclass(frozen=True)
class Post:
    text: str
    priority: str = "normal"
    expires_at: datetime | None = None

    def body(self) -> dict:
        out = {"text": self.text, "priority": self.priority, "source": SOURCE}
        if self.expires_at:
            out["expires_at"] = self.expires_at.isoformat()
        return out


PRIORITY = re.compile(r"^!(high|normal|low)\b\s*", re.I)
UNTIL = re.compile(r"\s*\b(?:until|bis)\s+(\d{1,2})(?::|\.|h)?(\d{2})?\s*(?:uhr)?\s*$", re.I)


def expiry_at(hour: int, minute: int, now: datetime) -> datetime:
    """The next time the clock shows hour:minute: today, or tomorrow if it has passed."""
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ParseError(f"{hour:02d}:{minute:02d} is not a time of day")
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def parse(content: str, now: datetime, priority: str | None = None, until: str | None = None) -> Post:
    """Read `!high`/`!low` at the start and `until 18:00` at the end of a post.

    `priority` and `until` come from slash command options and win over the
    text. `now` must be timezone-aware in the household's timezone.
    """
    text = " ".join((content or "").split())
    m = PRIORITY.match(text)
    if m:
        priority = priority or m.group(1).lower()
        text = text[m.end():]
    if until is not None:
        m2 = re.fullmatch(r"\s*(\d{1,2})(?::|\.|h)?(\d{2})?\s*", until)
        if not m2:
            raise ParseError(f"Could not read the time {until!r}; use HH:MM, for example 18:00.")
        expires = expiry_at(int(m2.group(1)), int(m2.group(2) or 0), now)
    else:
        m2 = UNTIL.search(text)
        expires = None
        if m2:
            expires = expiry_at(int(m2.group(1)), int(m2.group(2) or 0), now)
            text = text[:m2.start()]
    text = text.strip()
    if not text:
        raise ParseError("Nothing to show: the message is empty.")
    if len(text) > MAX_TEXT:
        raise ParseError(f"Too long for the screen: {len(text)} characters, the limit is {MAX_TEXT}.")
    return Post(text, priority or "normal", expires)


# --- backend --------------------------------------------------------------
class BackendError(Exception):
    pass


class Frame:
    """The few backend calls the bridge needs, with the agent token."""

    def __init__(self, base: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {token}"},
                                      timeout=10, transport=transport)

    async def _call(self, method: str, path: str, **kw):
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise BackendError(f"Frame backend unreachable ({type(e).__name__}).") from e
        if r.status_code >= 400:
            raise BackendError(f"Frame backend said {r.status_code}: {_detail(r)}")
        return r.json()

    async def post(self, post: Post) -> dict:
        return await self._call("POST", "/v1/messages", json=post.body())

    async def active(self) -> list[dict]:
        return await self._call("GET", "/v1/messages", params={"scope": "active"})

    async def dismiss(self, message_id: str) -> dict:
        return await self._call("POST", f"/v1/messages/{message_id}/dismiss")

    async def close(self):
        await self.http.aclose()


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except Exception:
        return r.text[:200] or r.reason_phrase
    if isinstance(d, list):  # pydantic validation errors
        return "; ".join(str(e.get("msg", e)) for e in d)
    return str(d)


# --- bridge logic (no Discord objects, so it can be tested) ---------------
@dataclass(frozen=True)
class Reply:
    ok: bool
    text: str = ""


NOT_ALLOWED = Reply(False, "You are not on the allow-list for the Frame screen.")


class Bridge:
    def __init__(self, cfg: Config, frame: Frame, clock=None):
        self.cfg, self.frame = cfg, frame
        self.clock = clock or (lambda: datetime.now(cfg.tz))

    def allowed(self, user_id: int) -> bool:
        return user_id in self.cfg.allowed_users

    async def submit(self, user_id: int, content: str, priority: str | None = None,
                     until: str | None = None) -> Reply:
        if not self.allowed(user_id):
            return NOT_ALLOWED
        try:
            post = parse(content, self.clock(), priority, until)
            doc = await self.frame.post(post)
        except (ParseError, BackendError) as e:
            return Reply(False, str(e))
        when = f", until {post.expires_at:%H:%M}" if post.expires_at else ""
        return Reply(True, f"On the screen ({post.priority}{when}). id `{doc.get('id', '?')}`")

    async def listing(self, user_id: int) -> Reply:
        if not self.allowed(user_id):
            return NOT_ALLOWED
        try:
            items = await self.frame.active()
        except BackendError as e:
            return Reply(False, str(e))
        if not items:
            return Reply(True, "No messages on the screen.")
        lines = []
        for m in items:
            exp = datetime.fromisoformat(m["expires_at"]).astimezone(self.cfg.tz)
            lines.append(f"`{m['id']}` **{m['priority']}** {discord.utils.escape_markdown(m['text'])}"
                         f" (until {exp:%H:%M}, from {m.get('source') or '?'})")
        return Reply(True, "\n".join(lines))

    async def dismiss(self, user_id: int, message_id: str) -> Reply:
        if not self.allowed(user_id):
            return NOT_ALLOWED
        try:
            await self.frame.dismiss(message_id.strip())
        except BackendError as e:
            return Reply(False, str(e))
        return Reply(True, f"Dismissed `{message_id.strip()}`.")


# --- Discord wiring -------------------------------------------------------
def build_client(bridge: Bridge) -> discord.Client:
    cfg = bridge.cfg
    intents = discord.Intents.default()
    intents.message_content = cfg.channel_id is not None  # privileged; only needed to read the channel
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)
    group = app_commands.Group(name="frame", description="Messages on the Frame screen")

    @group.command(name="post", description="Show a message on the Frame screen")
    @app_commands.choices(priority=[app_commands.Choice(name=p, value=p) for p in ("low", "normal", "high")])
    @app_commands.describe(text=f"Up to {MAX_TEXT} characters", priority="Default: normal",
                           until="Hide it after this time, e.g. 18:00 (default: end of day)")
    async def post_cmd(inter: discord.Interaction, text: str,
                       priority: app_commands.Choice[str] | None = None, until: str | None = None):
        r = await bridge.submit(inter.user.id, text, priority.value if priority else None, until)
        await inter.response.send_message(("✅ " if r.ok else "") + r.text, ephemeral=True)

    @group.command(name="list", description="Messages on the Frame screen right now")
    async def list_cmd(inter: discord.Interaction):
        r = await bridge.listing(inter.user.id)
        await inter.response.send_message(r.text[:2000], ephemeral=True)

    @group.command(name="dismiss", description="Take a message off the Frame screen")
    @app_commands.describe(message="The message to dismiss")
    async def dismiss_cmd(inter: discord.Interaction, message: str):
        r = await bridge.dismiss(inter.user.id, message)
        await inter.response.send_message(r.text, ephemeral=True)

    @dismiss_cmd.autocomplete("message")
    async def dismiss_choices(inter: discord.Interaction, current: str):
        if not bridge.allowed(inter.user.id):
            return []
        try:
            items = await bridge.frame.active()
        except BackendError:
            return []
        cur = current.lower()
        return [app_commands.Choice(name=f"{m['text']}"[:100], value=m["id"]) for m in items
                if cur in m["text"].lower() or cur in m["id"]][:25]

    tree.add_command(group)

    @client.event
    async def setup_hook():
        guild = discord.Object(cfg.guild_id) if cfg.guild_id else None
        if guild:  # guild commands appear at once; global ones can take up to an hour
            tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)

    @client.event
    async def on_ready():
        log.info("signed in as %s; channel %s; %d allowed users",
                 client.user, cfg.channel_id or "(slash command only)", len(cfg.allowed_users))

    @client.event
    async def on_message(msg: discord.Message):
        if cfg.channel_id is None or msg.channel.id != cfg.channel_id or msg.author.bot:
            return
        if msg.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        r = await bridge.submit(msg.author.id, msg.clean_content)
        if r.ok:
            await msg.add_reaction("✅")
        elif r is NOT_ALLOWED:
            await msg.add_reaction("⛔")
        else:
            await msg.reply(f"❌ {r.text}", mention_author=False)

    return client


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.from_env()
    bridge = Bridge(cfg, Frame(cfg.backend, cfg.agent_token))
    build_client(bridge).run(cfg.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
