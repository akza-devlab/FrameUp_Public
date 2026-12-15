"""The briefing picture. No Chromium is needed: a stand-in browser writes a PNG of the size it
is asked for, so these tests check the plumbing, not the pixels."""
import re
import struct
import zlib

import pytest

from test_api import client, h  # noqa: F401  (the shared fixture)

from app.render import HEIGHT, WIDTH, content_key, dashboard_url, png_size


def fake_png(w, h_):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    row = b"\x00" + b"\x20\x20\x20" * w
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h_, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * h_)) + chunk(b"IEND", b""))


@pytest.fixture()
def browser(client, monkeypatch):
    calls = []

    async def runner(cmd):
        calls.append(cmd)
        w, hh = map(int, re.search(r"--window-size=(\d+),(\d+)", " ".join(cmd)).groups())
        out = next(c for c in cmd if c.startswith("--screenshot=")).split("=", 1)[1]
        with open(out, "wb") as f:
            f.write(fake_png(w, hh))

    monkeypatch.setenv("FRAME_CHROMIUM", "/fake/chromium")
    client.main.ctx.briefing.runner = runner
    return calls


def test_demo_briefing_renders_to_a_4k_png(client, browser):
    r = client.get("/v1/briefing.png", headers=h("controller"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert png_size(r.content) == (WIDTH, HEIGHT) == (3840, 2160)
    cmd = browser[0]
    assert cmd[0] == "/fake/chromium" and "--headless" in cmd
    url = cmd[-1]
    assert url.startswith("http://127.0.0.1:8000/dashboard/#")     # our own server, nothing third-party
    assert "token=tv" in url


def test_nothing_is_redrawn_while_the_feed_is_unchanged(client, browser):
    first = client.get("/v1/briefing.png", headers=h("controller"))
    again = client.get("/v1/briefing.png", headers=h("controller"))
    assert again.content == first.content and len(browser) == 1
    # a controller that already holds this picture is told so without any data
    same = client.get("/v1/briefing.png", headers={**h("controller"), "If-None-Match": first.headers["etag"]})
    assert same.status_code == 304 and not same.content and len(browser) == 1


def test_a_changed_feed_draws_a_new_picture(client, browser):
    first = client.get("/v1/briefing.png", headers=h("controller"))
    client.post("/v1/messages", headers=h("agent"), json={"text": "Bins out tonight"})
    second = client.get("/v1/briefing.png", headers=h("controller"))
    assert second.headers["etag"] != first.headers["etag"] and len(browser) == 2


def test_only_the_controller_may_fetch_it(client, browser):
    assert client.get("/v1/briefing.png").status_code == 401
    assert client.get("/v1/briefing.png", headers=h("tv")).status_code == 403
    assert client.get("/v1/briefing.png", headers=h("agent")).status_code == 403


def test_no_browser_gives_a_plain_error(client, monkeypatch):
    monkeypatch.setenv("FRAME_CHROMIUM", "")
    monkeypatch.setattr("app.render.shutil.which", lambda name: None)
    r = client.get("/v1/briefing.png", headers=h("controller"))
    assert r.status_code == 503 and "Chromium" in r.json()["detail"]


def test_the_generation_time_does_not_count_as_a_change():
    assert content_key({"generated_at": "a", "x": 1}) == content_key({"generated_at": "b", "x": 1})
    assert content_key({"x": 1}) != content_key({"x": 2})
    assert "token=a%26b" in dashboard_url("http://h", "a&b")


def test_find_browser_prefers_env_then_path(monkeypatch):
    from app import render
    monkeypatch.setenv("FRAME_CHROMIUM", "/x/chrome")
    assert render.find_browser() == "/x/chrome"
    monkeypatch.delenv("FRAME_CHROMIUM")
    monkeypatch.setattr(render.shutil, "which", lambda n: "/usr/bin/" + n if n == "google-chrome" else None)
    assert render.find_browser() == "/usr/bin/google-chrome"
    monkeypatch.setattr(render.shutil, "which", lambda n: None)
    assert render.find_browser() is None


def test_png_size_reads_header_and_refuses_other_data():
    assert png_size(fake_png(7, 9)) == (7, 9)
    with pytest.raises(ValueError):
        png_size(b"GIF89a" + b"\x00" * 30)


def test_run_browser_success_failure_and_timeout(monkeypatch):
    import asyncio
    import sys
    from app import render
    asyncio.run(render.run_browser([sys.executable, "-c", "pass"]))
    with pytest.raises(RuntimeError, match="code 3"):
        asyncio.run(render.run_browser([sys.executable, "-c", "import sys; sys.exit(3)"]))

    real_wait_for = asyncio.wait_for

    async def short(coro, timeout):
        return await real_wait_for(coro, 0.2)
    monkeypatch.setattr(render.asyncio, "wait_for", short)
    with pytest.raises(RuntimeError, match="too long"):
        asyncio.run(render.run_browser([sys.executable, "-c", "import time; time.sleep(30)"]))


def test_wrong_sized_picture_is_refused_and_not_kept():
    import asyncio
    from app.render import BriefingImage

    async def runner(cmd):
        out = next(c for c in cmd if c.startswith("--screenshot=")).split("=", 1)[1]
        with open(out, "wb") as f:
            f.write(fake_png(100, 100))
    img = BriefingImage(runner)
    with pytest.raises(RuntimeError, match="wrong size"):
        asyncio.run(img.get({"x": 1}, "http://h/", browser="/fake"))
    assert img.png is None and img.renders == 0


def test_briefing_settings_are_stored_validated_and_scheduled(client):
    s = client.get("/v1/settings", headers=h("admin")).json()
    assert s["briefing_display"] == "app" and s["art_push_minutes"] == 30
    sched = client.get("/v1/schedule", headers=h("controller")).json()
    assert sched["briefing_display"] == "app"
    s.update(briefing_display="art", art_push_minutes=45)
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200
    sched = client.get("/v1/schedule", headers=h("controller")).json()
    assert (sched["briefing_display"], sched["art_push_minutes"]) == ("art", 45)
    for bad in ({"briefing_display": "video"}, {"art_push_minutes": 0}, {"art_push_minutes": 5000}):
        assert client.put("/v1/settings", headers=h("admin"), json={**s, **bad}).status_code == 422
