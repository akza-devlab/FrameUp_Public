"""Renders the briefing screen to a 3840x2160 PNG for "briefing as art".

The picture comes from the same dashboard the TV app shows, loaded by a headless
Chromium on this server from this server's own address, so nothing is fetched from
third-party hosts. A new picture is made only when what the screen shows has changed.
"""
import asyncio
import hashlib
import json
import os
import shutil
import struct
import tempfile
from urllib.parse import quote

WIDTH, HEIGHT = 3840, 2160
BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")


def find_browser() -> str | None:
    """FRAME_CHROMIUM names the binary; otherwise the usual names on PATH."""
    return os.environ.get("FRAME_CHROMIUM") or next((p for b in BROWSERS if (p := shutil.which(b))), None)


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    return struct.unpack(">II", data[16:24])


def content_key(feed: dict) -> str:
    """Identifies what the screen shows. The generation time and the message expiry
    timestamps do not change the picture, so they are left out."""
    body = {k: v for k, v in feed.items() if k != "generated_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def dashboard_url(base: str, token: str) -> str:
    """The dashboard reads the live feed with the TV role's token, like the TV app does."""
    frag = f"backend={quote(base, safe='')}&token={quote(token, safe='')}"
    return f"{base.rstrip('/')}/dashboard/#{frag}"


async def run_browser(cmd: list[str]) -> None:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), 90)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("the browser took too long to draw the briefing")
    if proc.returncode != 0:
        raise RuntimeError(f"the browser stopped with code {proc.returncode}")


class BriefingImage:
    """Keeps the last picture; draws a new one only when the content key changes."""

    def __init__(self, runner=None):
        self.runner = runner or run_browser
        self.key: str | None = None
        self.png: bytes | None = None
        self.renders = 0
        self._lock = asyncio.Lock()

    async def get(self, feed: dict, url: str, browser: str | None = None) -> tuple[str, bytes]:
        key = content_key(feed)
        async with self._lock:
            if key == self.key and self.png:
                return key, self.png
            browser = browser or find_browser()
            if not browser:
                raise RuntimeError("no Chromium found on the server (set FRAME_CHROMIUM)")
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "briefing.png")
                await self.runner([
                    browser, "--headless", "--disable-gpu", "--hide-scrollbars",
                    f"--window-size={WIDTH},{HEIGHT}", "--force-device-scale-factor=1",
                    "--virtual-time-budget=10000", f"--user-data-dir={tmp}/profile",
                    f"--screenshot={out}", url])
                with open(out, "rb") as f:
                    png = f.read()
            if png_size(png) != (WIDTH, HEIGHT):
                raise RuntimeError("the briefing picture has the wrong size")
            self.key, self.png = key, png
            self.renders += 1
            return key, png
