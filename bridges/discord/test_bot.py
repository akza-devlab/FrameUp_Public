import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from bot import NOT_ALLOWED, Bridge, Config, Frame, ParseError, build_client, parse

TZ = ZoneInfo("Europe/Vienna")
NOW = datetime(2026, 11, 18, 9, 30, tzinfo=TZ)
ALICE, MALLORY = 111, 999


def cfg(**kw):
    base = dict(discord_token="d", backend="http://frame", agent_token="agent",
                allowed_users=frozenset({ALICE}), channel_id=42)
    return Config(**{**base, **kw})


class FakeBackend:
    """Stands in for the Frame backend and records every request."""

    def __init__(self, status=201, detail=None):
        self.calls, self.status, self.detail = [], status, detail

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, req.url.path, body, req.headers.get("authorization")))
        if self.status >= 400:
            return httpx.Response(self.status, json={"detail": self.detail})
        if req.method == "GET":
            return httpx.Response(200, json=[{"id": "m1", "text": "Hi *there*", "priority": "high",
                                              "expires_at": "2026-11-18T23:00:00+00:00", "source": "Discord"}])
        return httpx.Response(self.status, json={"id": "m1", **(body or {})})


def bridge(backend=None, **kw):
    backend = backend or FakeBackend()
    c = cfg(**kw)
    return Bridge(c, Frame(c.backend, c.agent_token, httpx.MockTransport(backend)), clock=lambda: NOW), backend


def run(coro):
    return asyncio.run(coro)


# --- parsing --------------------------------------------------------------
def test_plain_text_is_normal_without_expiry():
    p = parse("  Dinner   at 19:00 ", NOW)
    assert (p.text, p.priority, p.expires_at) == ("Dinner at 19:00", "normal", None)
    assert p.body() == {"text": "Dinner at 19:00", "priority": "normal", "source": "Discord"}


@pytest.mark.parametrize("raw,prio", [("!high Call mum", "high"), ("!LOW Call mum", "low"),
                                      ("!normal Call mum", "normal"), ("!highway Call mum", "normal")])
def test_priority_prefix(raw, prio):
    p = parse(raw, NOW)
    assert p.priority == prio
    assert p.text == ("!highway Call mum" if raw.startswith("!highway") else "Call mum")


@pytest.mark.parametrize("raw,hm", [("Pick up the kids until 18:00", (18, 0)), ("Laundry until 17.30", (17, 30)),
                                    ("Laundry bis 18 Uhr", (18, 0)), ("Laundry until 9", (9, 0))])
def test_until_suffix(raw, hm):
    p = parse(raw, NOW)
    assert p.text in ("Pick up the kids", "Laundry")
    exp = p.expires_at
    assert (exp.hour, exp.minute) == hm and exp.tzinfo == TZ
    # 09:00 has already passed at 09:30, so it means tomorrow
    assert exp.day == (19 if hm == (9, 0) else 18)
    assert p.body()["expires_at"] == exp.isoformat()


def test_until_and_priority_together():
    p = parse("!high Bins out tonight until 22:15", NOW)
    assert (p.text, p.priority, p.expires_at.isoformat()) == \
        ("Bins out tonight", "high", "2026-11-18T22:15:00+01:00")


def test_slash_options_win_over_text():
    p = parse("!low Hello until 12:00", NOW, priority="high", until="20:00")
    assert p.priority == "high" and p.expires_at.hour == 20
    assert p.text == "Hello until 12:00"


@pytest.mark.parametrize("raw,until", [("x until 25:00", None), ("x", "noon"), ("x", "18:75")])
def test_bad_times_are_rejected(raw, until):
    with pytest.raises(ParseError):
        parse(raw, NOW, until=until)


def test_length_limit_counts_the_shown_text():
    assert len(parse("!high " + "a" * 140 + " until 18:00", NOW).text) == 140
    with pytest.raises(ParseError, match="141 characters"):
        parse("a" * 141, NOW)
    with pytest.raises(ParseError, match="empty"):
        parse("!high until 18:00", NOW)


# --- bridge ---------------------------------------------------------------
def test_submit_posts_to_backend_with_agent_token():
    b, be = bridge()
    r = run(b.submit(ALICE, "!high Leaving late until 20:00"))
    assert r.ok and "m1" in r.text
    assert be.calls == [("POST", "/v1/messages", {"text": "Leaving late", "priority": "high", "source": "Discord",
                                                  "expires_at": "2026-11-18T20:00:00+01:00"}, "Bearer agent")]


def test_allow_list_blocks_without_calling_backend():
    b, be = bridge()
    assert run(b.submit(MALLORY, "hello")) is NOT_ALLOWED
    assert run(b.listing(MALLORY)) is NOT_ALLOWED
    assert run(b.dismiss(MALLORY, "m1")) is NOT_ALLOWED
    assert be.calls == []


def test_too_long_is_an_error_and_not_posted():
    b, be = bridge()
    r = run(b.submit(ALICE, "a" * 141))
    assert not r.ok and "141" in r.text and be.calls == []


def test_backend_errors_are_reported():
    b, _ = bridge(FakeBackend(422, [{"msg": "String should have at most 140 characters"}]))
    r = run(b.submit(ALICE, "hi"))
    assert not r.ok and "422" in r.text and "at most 140" in r.text
    b, _ = bridge(FakeBackend(401, "bad token"))
    assert run(b.submit(ALICE, "hi")).text == "Frame backend said 401: bad token"


def test_unreachable_backend():
    def down(req):
        raise httpx.ConnectError("refused")
    b, _ = bridge(down)
    r = run(b.submit(ALICE, "hi"))
    assert not r.ok and "unreachable" in r.text


def test_list_and_dismiss():
    b, be = bridge()
    r = run(b.listing(ALICE))
    assert r.ok and "`m1` **high** Hi \\*there\\* (until 00:00, from Discord)" == r.text
    r = run(b.dismiss(ALICE, " m1 "))
    assert r.ok and be.calls[-1][:2] == ("POST", "/v1/messages/m1/dismiss")


# --- config and wiring ----------------------------------------------------
def test_config_from_env():
    c = Config.from_env({"DISCORD_TOKEN": "t", "FRAME_BACKEND": "https://frame.example.org/",
                         "FRAME_AGENT_TOKEN": "a", "DISCORD_ALLOWED_USERS": "1, 2 3", "DISCORD_CHANNEL_ID": "42"})
    assert c.allowed_users == {1, 2, 3} and c.backend == "https://frame.example.org"
    assert c.channel_id == 42 and c.guild_id is None and c.tz == TZ
    with pytest.raises(SystemExit, match="DISCORD_ALLOWED_USERS"):
        Config.from_env({"DISCORD_TOKEN": "t", "FRAME_BACKEND": "x", "FRAME_AGENT_TOKEN": "a"})
    with pytest.raises(SystemExit, match="user IDs"):
        Config.from_env({"DISCORD_TOKEN": "t", "FRAME_BACKEND": "x", "FRAME_AGENT_TOKEN": "a",
                         "DISCORD_ALLOWED_USERS": "alice"})


def test_client_builds_with_frame_commands():
    b, _ = bridge()
    client = build_client(b)
    assert client.intents.message_content
    b2, _ = bridge(channel_id=None)
    assert not build_client(b2).intents.message_content
