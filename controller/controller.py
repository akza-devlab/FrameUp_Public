#!/usr/bin/env python3
"""Frame Ambient home controller.

Runs on an always-on device on the same network as the TV. Once a minute it
reads the schedule from the backend, reads the TV's state, and acts only when
the two differ. It makes outbound calls only and opens no ports.
"""
import argparse
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import yaml

from tv import AppMissing, FrameTV, MockTV, TVState

VERSION = "1.0"
log = logging.getLogger("frame.controller")


def want_mode(schedule: dict | None, now: datetime) -> tuple[str, str | None]:
    """The mode the timeline asks for at `now`, and a key naming that segment."""
    if not schedule:
        return "ambient", None
    for seg in schedule.get("timeline", []):
        if datetime.fromisoformat(seg["start"]) <= now < datetime.fromisoformat(seg["end"]):
            return seg["mode"], f"{seg['mode']}@{seg['start'][:16]}"
    return "ambient", None


def decide(state: TVState, mode: str, skipped: bool, wake: bool = False, manage_power: bool = False,
           art_in_app: bool = False) -> str:
    """Pure decision: which single action (if any) brings the TV to `mode`.

    Returns one of: none, launch_app, art_on, power_off, wake, skip.
    `skip` means someone is using the TV, so this window is left alone.
    With `art_in_app` the app itself shows the art between briefings, so "ambient" means
    the app (brought back from Samsung's Art Mode), not Art Mode.
    """
    if mode in ("briefing", "alert"):
        if state.app_visible:
            return "none"
        if skipped:
            return "none"
        if not state.power:
            return "wake" if wake else "none"
        if state.art_mode:
            return "launch_app"
        return "skip"  # on, not art, not our app: a streaming app or an HDMI input
    if mode == "off":
        if manage_power and state.power and (state.art_mode or state.app_visible):
            return "power_off"
        return "art_on" if state.app_visible else "none"
    if art_in_app:  # ambient, shown by the app; a TV in use or in standby is left alone
        return "launch_app" if state.power and state.art_mode and not state.app_visible else "none"
    return "art_on" if state.app_visible else "none"  # ambient


class Controller:
    def __init__(self, cfg: dict, tv):
        self.cfg, self.tv = cfg, tv
        self.cache_file = cfg.get("cache_file", "schedule-cache.json")
        self.schedule: dict | None = None
        self.last_contact: datetime | None = None
        self.skipped_key: str | None = None
        self.woken_key: str | None = None
        self.last_state = TVState()
        self.briefing_art_file = self.cache_file + ".briefing-art"
        self.art = self._load_art()  # briefing-as-art state (separate from the rotation memory below)
        self.art_file = cfg.get("art_state_file", "art-state.json")
        self._art: dict | None = None
        self.http = httpx.Client(
            base_url=cfg["backend_url"].rstrip("/"), timeout=10,
            headers={"Authorization": f"Bearer {cfg['token']}"},
        )
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, encoding="utf-8") as f:
                    saved = json.load(f)
                self.schedule = saved["schedule"]
                self.last_contact = datetime.fromisoformat(saved["at"])
            except Exception:
                log.warning("ignoring unreadable schedule cache")

    def refresh(self, now: datetime) -> None:
        try:
            r = self.http.get("/v1/schedule")
            r.raise_for_status()
            self.schedule, self.last_contact = r.json(), now
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump({"at": now.isoformat(), "schedule": self.schedule}, f)
        except Exception as exc:
            log.warning("backend unreachable, following the last known schedule: %s", exc)

    # --- briefing as art ----------------------------------------------------
    # Never run on a real TV. In this mode the briefing is a picture uploaded to the
    # TV's art, so the TV stays in Art Mode; the picture it replaced is shown again after.
    def _load_art(self) -> dict:
        try:
            with open(self.briefing_art_file, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"ids": [], "previous": None, "etag": None, "pushed_at": None, "showing": None}

    def _save_art(self) -> None:
        with open(self.briefing_art_file, "w", encoding="utf-8") as f:
            json.dump(self.art, f)

    def fetch_briefing(self, etag: str | None) -> tuple[str, bytes | None]:
        """The current briefing picture; no bytes when it is still the one with `etag`."""
        r = self.http.get("/v1/briefing.png", headers={"If-None-Match": f'"{etag}"'} if etag else {}, timeout=120)
        if r.status_code == 304:
            return etag, None
        r.raise_for_status()
        return r.headers["etag"].strip('"'), r.content

    def _delete_ids(self, keep: str | None = None) -> None:
        left = []
        for cid in self.art["ids"]:
            if cid == keep:
                left.append(cid)
                continue
            try:
                self.tv.art_delete(cid)
            except Exception as exc:
                log.warning("could not delete art %s: %s", cid, exc)
                left.append(cid)
        self.art["ids"] = left

    def push_briefing(self, now: datetime) -> str:
        """Upload and show the briefing picture, only when it changed and not too soon
        after the last upload. Returns the action taken, or "none"."""
        a = self.art
        minutes = int((self.schedule or {}).get("art_push_minutes", 30))
        if a["showing"] and a["pushed_at"]:
            if now - datetime.fromisoformat(a["pushed_at"]) < timedelta(minutes=minutes):
                return "none"
        etag, png = self.fetch_briefing(a["etag"])
        if png is None and a["showing"]:
            return "none"                      # unchanged and already on screen
        if png is None:                         # unchanged but not showing: the picture is still on the TV
            if a["ids"]:
                self.tv.art_select(a["ids"][-1])
                a["showing"] = a["ids"][-1]
                self._save_art()
                return "art_select"
            etag, png = self.fetch_briefing(None)
        if self.cfg.get("dry_run"):
            log.info("dry run: would upload the briefing picture")
            return "none"
        if not a["showing"]:
            a["previous"] = self.tv.current_art()
        cid = self.tv.art_upload(png)
        a["ids"].append(cid)
        self._save_art()                        # remember it before anything else can fail
        self.tv.art_select(cid)
        a.update(showing=cid, etag=etag, pushed_at=now.isoformat())
        self._delete_ids(keep=cid)
        self._save_art()
        return "art_push"

    def return_to_rotation(self, state: TVState) -> str:
        """After the briefing window: show the earlier art again and delete our pictures."""
        a = self.art
        if self.cfg.get("dry_run"):
            log.info("dry run: would return to the rotation art and delete the briefing pictures")
            return "none"
        if state.art_mode and a["previous"]:
            try:
                self.tv.art_select(a["previous"])
            except Exception as exc:
                log.warning("could not show the earlier art again: %s", exc)
        self._delete_ids()
        if not a["ids"]:
            a.update(previous=None, etag=None, pushed_at=None, showing=None)
        self._save_art()
        return "art_restore"

    def art_action(self, state: TVState, mode: str, now: datetime) -> str | None:
        """The briefing-as-art step for this check, or None to let `decide` handle it."""
        a = self.art
        display = (self.schedule or {}).get("briefing_display", "app")
        if display == "art" and mode == "briefing" and state.power and state.art_mode:
            return self.push_briefing(now)
        if (a["ids"] or a["showing"]) and state.power and state.art_mode is not None:
            return self.return_to_rotation(state)
        return None

    def tick(self, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc).astimezone()
        self.refresh(now)
        mode, key = want_mode(self.schedule, now)

        # Without fresh data for too long the dashboard would only show old news.
        limit = (self.schedule or {}).get("art_fallback_minutes", 60)
        stale = self.last_contact is None or now - self.last_contact > timedelta(minutes=limit)
        if stale and mode in ("briefing", "alert"):
            mode = "ambient"

        state = self.last_state = self.tv.state()
        problem = None
        try:
            art = self.art_action(state, mode, now)
        except Exception as exc:
            art, problem = "none", f"briefing as art failed: {exc}"
            log.error(problem)
        if art is not None:
            self.heartbeat(state, None if art == "none" else art, problem)
            return art
        # Where art shows: "app" (the dashboard shows the pictures) or "samsung" (Samsung's Art
        # Mode, with the pictures sent there). A backend from before the choice means "samsung".
        display = (self.schedule or {}).get("art_display", "samsung")
        action = decide(state, mode, skipped=key is not None and key == self.skipped_key,
                        wake=bool(self.cfg.get("wake_on_lan")) and key != self.woken_key,
                        manage_power=bool(self.cfg.get("manage_power")), art_in_app=display == "app")
        if action == "skip":
            self.skipped_key = key
            log.info("TV is in use, leaving it alone for this window")
        elif action != "none":
            if self.cfg.get("dry_run"):
                log.info("dry run: would %s (want %s, TV %s)", action, mode, state.as_dict())
            else:
                try:
                    getattr(self.tv, action)()
                    log.info("%s (want %s)", action, mode)
                    if action == "wake":
                        self.woken_key = key
                except AppMissing:
                    problem = "The dashboard app is missing on the TV. Run scripts/install-tv.sh again."
                    self.skipped_key = key
                    log.error(problem)
                except Exception as exc:
                    problem = f"{action} failed: {exc}"
                    log.error(problem)
        # Sending the pictures to Samsung's Art Mode: only when art shows there, while the TV is
        # in Art Mode (so no other app or input is on), the schedule wants art, and nothing else
        # was just done to the TV. manage_art: false in config.yaml switches it off on this side.
        if (action == "none" and mode == "ambient" and display == "samsung" and self.cfg.get("manage_art", True)
                and not self.cfg.get("dry_run")
                and state.power and state.art_mode is True and not state.app_visible):
            problem = self.sync_art()
        self.heartbeat(state, None if action in ("none", "skip") else action, problem)
        return action

    # --- art ---------------------------------------------------------------
    def _art_memory(self) -> dict:
        if self._art is None:
            self._art = {"uploaded": {}, "selected": None}
            try:
                with open(self.art_file, encoding="utf-8") as f:
                    self._art.update(json.load(f))
            except FileNotFoundError:
                pass
            except Exception:
                log.warning("ignoring unreadable art memory")
        return self._art

    def _art_save(self) -> None:
        with open(self.art_file, "w", encoding="utf-8") as f:
            json.dump(self._art, f)

    def sync_art(self) -> str | None:
        """Makes the Frame show the picture the backend names for now. Each picture is
        uploaded to the TV once (remembered by its id and checksum); selecting happens only
        when the choice changes. Returns a problem text, or None."""
        mem = self._art_memory()
        try:
            r = self.http.get("/v1/art/current")
            r.raise_for_status()
            want = r.json()
            if not want.get("id"):
                return None
            key = f"{want['id']}:{want['sha256']}"
            if mem["selected"] == key and key in mem["uploaded"]:
                return None
            if key not in mem["uploaded"]:
                f = self.http.get(want["file"], timeout=60)
                f.raise_for_status()
                mem["uploaded"][key] = self.tv.upload_art(f.content, "png" if want["content_type"] == "image/png" else "jpeg")
                self._art_save()
                log.info("uploaded art %s to the TV", want["id"])
            try:
                self.tv.select_art(mem["uploaded"][key])
            except Exception:
                mem["uploaded"].pop(key, None)    # the TV lost it: send it again next time
                self._art_save()
                raise
            mem["selected"] = key
            self._art_save()
            log.info("showing art %s", want["id"])
        except Exception as exc:
            log.warning("art rotation failed: %s", exc)
            return f"art rotation failed: {exc}"
        return None

    def heartbeat(self, state: TVState, action: str | None, problem: str | None) -> None:
        try:
            self.http.post("/v1/heartbeat", json={
                "tv": state.as_dict(), "action": action, "problem": problem, "version": VERSION})
        except Exception:
            pass  # the next tick reports again

    def tick_within(self, seconds: float) -> bool:
        """Run one check, but give up waiting after `seconds`. The TV's websocket can stop
        answering mid-call and the library then waits for good; a stuck check is reported,
        and the caller restarts the process rather than hang with it."""
        done = threading.Event()

        def work():
            try:
                self.tick()
            except Exception:
                log.exception("tick failed")
            finally:
                done.set()

        threading.Thread(target=work, daemon=True).start()
        if done.wait(seconds):
            return True
        problem = f"The TV stopped answering during a check (over {seconds:g} s); the controller restarts."
        log.error(problem)
        self.heartbeat(self.last_state, None, problem)
        return False

    def run(self) -> None:
        every = int(self.cfg.get("poll_seconds", 60))
        deadline = int(self.cfg.get("check_deadline_seconds", 120))
        log.info("controller started, checking every %s s", every)
        while True:
            started = time.monotonic()
            if not self.tick_within(deadline):
                os._exit(3)  # Docker (restart: unless-stopped) or systemd (Restart=always) starts it again
            time.sleep(max(5, every - (time.monotonic() - started)))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("--once", action="store_true", help="run one check and exit")
    ap.add_argument("--dry-run", action="store_true", help="log what would happen, change nothing")
    ap.add_argument("--mock", action="store_true", help="use a simulated TV instead of a real one")
    ap.add_argument("--state", action="store_true", help="print what the TV reports and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["token"] = os.environ.get("FRAME_CONTROLLER_TOKEN", cfg.get("token", ""))
    if args.dry_run:
        cfg["dry_run"] = True
    t = cfg.get("tv", {})
    tv = MockTV() if args.mock else FrameTV(t["host"], t["app_id"], t.get("token_file", "tv-token.txt"), t.get("mac"))
    if args.state:
        print(tv.state().as_dict())
        return
    controller = Controller(cfg, tv)
    if args.once:
        print(controller.tick())
    else:
        controller.run()


if __name__ == "__main__":
    main()
