from datetime import datetime, timedelta, timezone

from controller import Controller, decide, want_mode
from tv import MockTV, TVState

NOW = datetime(2026, 11, 16, 7, 0, tzinfo=timezone.utc)


def sched(mode, minutes=60):
    return {"art_fallback_minutes": 60, "timeline": [
        {"start": (NOW - timedelta(minutes=5)).isoformat(), "end": (NOW + timedelta(minutes=minutes)).isoformat(),
         "mode": mode, "ref": None}]}


def test_decide():
    art, app = TVState(True, True, False), TVState(True, False, True)
    watching, off = TVState(True, False, False), TVState(False, None, False)
    assert decide(art, "briefing", False) == "launch_app"
    assert decide(app, "briefing", False) == "none"
    assert decide(watching, "briefing", False) == "skip"
    assert decide(art, "briefing", True) == "none"          # window was skipped earlier
    assert decide(off, "briefing", False) == "none"
    assert decide(off, "briefing", False, wake=True) == "wake"
    assert decide(app, "ambient", False) == "art_on"
    assert decide(watching, "ambient", False) == "none"     # never interrupt someone watching
    assert decide(art, "ambient", False) == "none"
    assert decide(app, "off", False) == "art_on"
    assert decide(art, "off", False, manage_power=True) == "power_off"
    assert decide(art, "off", False) == "none"
    # art shown by the app: ambient brings the app back from Art Mode, and leaves the rest alone
    assert decide(art, "ambient", False, art_in_app=True) == "launch_app"
    assert decide(app, "ambient", False, art_in_app=True) == "none"
    assert decide(watching, "ambient", False, art_in_app=True) == "none"
    assert decide(off, "ambient", False, art_in_app=True) == "none"
    assert decide(TVState(True, None, False), "ambient", False, art_in_app=True) == "none"   # Art Mode unknown
    assert decide(app, "off", False, art_in_app=True) == "art_on"          # quiet hours: the TV's own Art Mode
    assert decide(art, "briefing", False, art_in_app=True) == "launch_app"


def make(tmp_path, tv, schedule):
    c = Controller({"backend_url": "http://127.0.0.1:9", "token": "t", "cache_file": str(tmp_path / "c.json")}, tv)
    c.refresh = lambda now: None        # no backend in tests
    c.heartbeat = lambda *a: None
    c.schedule, c.last_contact = schedule, NOW
    return c


def test_window_start_and_end(tmp_path):
    tv = MockTV()
    c = make(tmp_path, tv, sched("briefing"))
    assert c.tick(NOW) == "launch_app" and tv.state().app_visible
    assert c.tick(NOW) == "none"
    c.schedule = sched("ambient")
    assert c.tick(NOW) == "art_on" and tv.state().art_mode


def test_tv_in_use_is_skipped_for_the_whole_window(tmp_path):
    tv = MockTV(art_mode=False)
    c = make(tmp_path, tv, sched("briefing"))
    assert c.tick(NOW) == "skip"
    tv.art_on(); tv.calls.clear()
    assert c.tick(NOW) == "none" and tv.calls == []


def test_power_cut_recovery(tmp_path):
    tv = MockTV(power=False, art_mode=None)
    c = make(tmp_path, tv, sched("briefing"))
    assert c.tick(NOW) == "none"
    tv.wake()                           # power returns, the Frame comes back in Art Mode
    assert c.tick(NOW) == "launch_app"


def test_missing_app_stays_on_art(tmp_path):
    tv = MockTV(installed=False)
    c = make(tmp_path, tv, sched("briefing"))
    c.tick(NOW)
    assert tv.state().art_mode and c.tick(NOW) == "none"


def test_stale_backend_returns_to_art(tmp_path):
    tv = MockTV(art_mode=False, app_visible=True)
    c = make(tmp_path, tv, sched("briefing"))
    c.last_contact = NOW - timedelta(minutes=61)
    assert c.tick(NOW) == "art_on"


def test_want_mode_defaults_to_ambient():
    assert want_mode(None, NOW) == ("ambient", None)
    assert want_mode(sched("briefing"), NOW + timedelta(hours=3))[0] == "ambient"


# --- art rotation, against a fake backend and a fake TV --------------------------
def art_backend(current):
    """A backend that serves `current` (a dict, mutable) and counts file downloads."""
    import httpx
    seen = {"downloads": 0}

    def handler(request):
        if request.url.path == "/v1/art/current":
            return httpx.Response(200, json=current["now"])
        if request.url.path.endswith("/file"):
            seen["downloads"] += 1
            return httpx.Response(200, content=b"PICTURE-" + request.url.path.split("/")[3].encode())
        return httpx.Response(404)
    return httpx.MockTransport(handler), seen


def pic(pid, kind="image/jpeg"):
    return {"id": pid, "sha256": "sum-" + pid, "content_type": kind, "file": f"/v1/art/{pid}/file"}


def make_art(tmp_path, tv, current, **cfg):
    import httpx
    c = make(tmp_path, tv, sched("ambient"))
    c.cfg.update({"manage_art": True, "art_state_file": str(tmp_path / "art.json"), **cfg})
    c.art_file = c.cfg["art_state_file"]
    transport, seen = art_backend(current)
    c.http = httpx.Client(base_url="http://backend", transport=transport)
    return c, seen


def test_art_is_uploaded_once_and_selected_on_schedule(tmp_path):
    tv = MockTV()
    cur = {"now": pic("a")}
    c, seen = make_art(tmp_path, tv, cur)
    c.tick(NOW)
    assert tv.calls == ["upload_art", "select_art"] and seen["downloads"] == 1
    assert tv.art_store["MY_F0001"] == ("jpeg", b"PICTURE-a") and tv.selected_art == "MY_F0001"
    c.tick(NOW)                                    # same choice: nothing happens
    assert tv.calls == ["upload_art", "select_art"]
    cur["now"] = pic("b", "image/png")
    c.tick(NOW)
    assert tv.calls[2:] == ["upload_art", "select_art"] and tv.art_store["MY_F0002"][0] == "png"
    cur["now"] = pic("a")                          # back to the first: selected again, not sent again
    c.tick(NOW)
    assert tv.calls[4:] == ["select_art"] and tv.selected_art == "MY_F0001" and seen["downloads"] == 2
    # and a restart remembers what is on the TV
    c2, seen2 = make_art(tmp_path, tv, cur)
    c2.tick(NOW)
    assert tv.calls[5:] == [] and seen2["downloads"] == 0


def test_art_is_left_alone_when_someone_is_watching_or_the_app_shows(tmp_path):
    for tv in (MockTV(art_mode=False), MockTV(art_mode=False, app_visible=True), MockTV(power=False, art_mode=None)):
        c, seen = make_art(tmp_path, tv, {"now": pic("a")})
        c.schedule = sched("ambient")
        c.tick(NOW)
        assert not [x for x in tv.calls if x.endswith("_art")] and seen["downloads"] == 0
    tv = MockTV()                                  # art mode, but a briefing is due: the briefing wins
    c, seen = make_art(tmp_path, tv, {"now": pic("a")})
    c.schedule = sched("briefing")
    assert c.tick(NOW) == "launch_app" and "upload_art" not in tv.calls
    tv = MockTV()                                  # quiet hours
    c, seen = make_art(tmp_path, tv, {"now": pic("a")})
    c.schedule = sched("off")
    c.tick(NOW)
    assert tv.calls == []


def test_art_is_off_unless_asked_for_and_never_in_a_dry_run(tmp_path):
    for cfg in ({"manage_art": False}, {"dry_run": True}):
        tv = MockTV()
        c, _ = make_art(tmp_path, tv, {"now": pic("a")}, **cfg)
        c.tick(NOW)
        assert tv.calls == []


def test_nothing_in_rotation_does_nothing(tmp_path):
    tv = MockTV()
    c, seen = make_art(tmp_path, tv, {"now": {"id": None}})
    c.tick(NOW)
    assert tv.calls == [] and seen["downloads"] == 0


def test_art_failures_are_reported_and_retried(tmp_path):
    tv = MockTV()
    c, _ = make_art(tmp_path, tv, {"now": pic("a")})
    sent = []
    c.heartbeat = lambda state, action, problem: sent.append(problem)
    tv.art_store = {}
    original = tv.select_art
    tv.select_art = lambda cid: (_ for _ in ()).throw(RuntimeError("TV said no"))
    c.tick(NOW)
    assert sent[-1] and "TV said no" in sent[-1]
    tv.select_art = original                        # the TV recovers; the picture is sent again if it was lost
    tv.art_store.clear()
    c.tick(NOW)
    assert sent[-1] is None and tv.selected_art == "MY_F0001"


def test_a_tv_that_stops_answering_cannot_hang_the_controller(tmp_path):
    import threading

    class HangingTV(MockTV):
        def __init__(self):
            super().__init__()
            self.release = threading.Event()

        def state(self):
            self.release.wait()             # the TV's socket never answers
            return super().state()

    tv = HangingTV()
    c = make(tmp_path, tv, sched("briefing"))
    sent = []
    c.heartbeat = lambda state, action, problem: sent.append(problem)
    assert c.tick_within(0.2) is False
    assert sent and "TV stopped answering" in sent[0]
    tv.release.set()
    assert c.tick_within(5) is True


def test_a_tv_in_standby_is_not_asked_about_art_mode():
    from tv import FrameTV

    asked = []

    class SleepingTV:            # a Frame in standby: REST answers, the art channel never does
        def rest_device_info(self):
            return {"device": {"PowerState": "standby"}}

        def art(self):
            asked.append("art")
            raise ConnectionError("no answer")

        def rest_app_status(self, app_id):
            asked.append("app")
            raise ConnectionError("no answer")

    tv = FrameTV.__new__(FrameTV)
    tv.tv, tv.app_id = SleepingTV(), "x"
    assert tv.state().as_dict() == {"power": False, "art_mode": None, "app_visible": False}
    assert asked == []


# --- briefing as art (fake TV only; never run on a real one) ------------------
def art_sched(mode, minutes=60, push=30):
    s = sched(mode, minutes)
    s.update(briefing_display="art", art_push_minutes=push)
    return s


def art_controller(tmp_path, tv, mode="briefing"):
    c = make(tmp_path, tv, art_sched(mode))
    state = {"etag": "a", "png": b"PNG-A"}

    def fetch(etag):
        return (etag, None) if etag == state["etag"] else (state["etag"], state["png"])

    c.fetch_briefing = fetch
    return c, state


def test_art_push_keeps_the_tv_in_art_mode_and_returns_to_rotation(tmp_path):
    tv = MockTV()
    c, _ = art_controller(tmp_path, tv)
    assert c.tick(NOW) == "art_push"
    assert tv.state().art_mode and not tv.state().app_visible and "launch_app" not in tv.calls
    assert tv.art[tv.shown] == b"PNG-A"
    c.schedule = art_sched("ambient")
    assert c.tick(NOW) == "art_restore"
    assert tv.shown == "MY-F0001" and list(tv.art) == ["MY-F0001"]     # rotation art back, ours deleted
    assert c.tick(NOW) == "none"


def test_art_push_is_rate_limited_and_only_when_changed(tmp_path):
    tv = MockTV()
    c, st = art_controller(tmp_path, tv)
    c.schedule = art_sched("briefing", minutes=200)
    c.tick(NOW)
    st["etag"], st["png"] = "b", b"PNG-B"
    assert c.tick(NOW + timedelta(minutes=10)) == "none"               # too soon
    assert tv.calls.count("art_upload") == 1
    assert c.tick(NOW + timedelta(minutes=31)) == "art_push"           # changed and allowed
    assert tv.calls.count("art_upload") == 2
    assert len(tv.art) == 2                                            # the first briefing picture was deleted
    c.last_contact = NOW + timedelta(minutes=69)                       # the backend is still being heard
    assert c.tick(NOW + timedelta(minutes=70)) == "none"               # unchanged: no upload
    assert tv.calls.count("art_upload") == 2


def test_art_setting_off_uses_the_app(tmp_path):
    tv = MockTV()
    c = make(tmp_path, tv, sched("briefing"))
    assert c.tick(NOW) == "launch_app" and "art_upload" not in tv.calls


def test_art_push_leaves_a_tv_in_use_alone(tmp_path):
    tv = MockTV(art_mode=False)
    c, _ = art_controller(tmp_path, tv)
    assert c.tick(NOW) == "skip" and "art_upload" not in tv.calls


def test_art_failure_is_reported_not_raised(tmp_path):
    tv = MockTV()
    c, _ = art_controller(tmp_path, tv)
    sent = []
    c.heartbeat = lambda state, action, problem: sent.append(problem)

    def broken(png):
        raise ConnectionError("no")

    tv.art_upload = broken
    assert c.tick(NOW) == "none" and "briefing as art failed" in sent[0]


def test_art_cleanup_survives_a_restart(tmp_path):
    tv = MockTV()
    c, _ = art_controller(tmp_path, tv)
    c.tick(NOW)
    again = Controller(c.cfg, tv)                                      # same files, new process
    again.refresh, again.heartbeat = (lambda now: None), (lambda *a: None)
    again.schedule, again.last_contact = art_sched("ambient"), NOW
    assert again.tick(NOW) == "art_restore" and list(tv.art) == ["MY-F0001"]


def test_a_stuck_art_mode_read_gives_up_and_frees_the_connection():
    # The TV answers its status, then keeps the art channel open with pings and never replies.
    import threading
    import time
    from tv import FrameTV

    class StuckConnection:
        def __init__(self):
            self.closed = threading.Event()

        def shutdown(self):
            self.closed.set()

    class StuckArt:
        def __init__(self):
            self.connection = StuckConnection()

        def get_artmode(self):
            self.connection.closed.wait(30)
            raise ConnectionError("socket closed")

    art = StuckArt()

    class FakeWS:
        def rest_device_info(self):
            return {"device": {"PowerState": "on"}}

        def art(self):
            return art

        def rest_app_status(self, app_id):
            return {"visible": False}

    tv = FrameTV.__new__(FrameTV)
    tv.tv, tv.app_id, tv.mac, tv.art_deadline = FakeWS(), "x", None, 0.3
    started = time.monotonic()
    state = tv.state()
    assert time.monotonic() - started < 2
    assert state.power and state.art_mode is None
    assert art.connection.closed.is_set()  # the stuck read was ended, not left running


def test_art_in_the_app_keeps_the_app_open_and_sends_nothing_to_samsung(tmp_path):
    tv = MockTV()                                  # in Samsung's Art Mode, nobody watching
    c, seen = make_art(tmp_path, tv, {"now": pic("a")})
    c.schedule = {**sched("ambient"), "art_display": "app"}
    assert c.tick(NOW) == "launch_app"
    assert c.tick(NOW) == "none"                   # the app shows the art now
    assert tv.calls == ["launch_app"] and seen["downloads"] == 0
    c.schedule = {**sched("ambient"), "art_display": "samsung"}
    assert c.tick(NOW) == "art_on"                 # switched to Samsung's Art Mode: the app closes
    c.tick(NOW)
    assert tv.calls[-2:] == ["upload_art", "select_art"]    # and the pictures are sent there


def test_every_art_mode_switch_has_a_deadline():
    import threading
    from tv import FrameTV

    class Stuck:
        def __init__(self):
            self.closed = threading.Event()
            self.connection = self

        def shutdown(self):
            self.closed.set()

        def set_artmode(self, on):
            self.closed.wait(30)
            raise ConnectionError("closed")

    class FakeWS:
        def art(self):
            return Stuck()

        def rest_app_run(self, app_id):
            self.ran = True

        def rest_app_close(self, app_id):
            pass

    tv = FrameTV.__new__(FrameTV)
    tv.tv, tv.app_id, tv.mac, tv.art_deadline = FakeWS(), "x", None, 0.3
    tv.launch_app()                                # leaving Art Mode timed out, the app still starts
    assert tv.tv.ran
    try:
        tv.art_on()
        raise AssertionError("art_on should report the timeout")
    except TimeoutError:
        pass
