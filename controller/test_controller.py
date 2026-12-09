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
