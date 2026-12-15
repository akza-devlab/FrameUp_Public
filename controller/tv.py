"""Talking to the TV. `FrameTV` uses the unofficial local API through the
samsungtvws library; `MockTV` stands in for it in tests and dry runs."""
import logging
import socket
import threading
from dataclasses import dataclass

log = logging.getLogger("frame.tv")


@dataclass
class TVState:
    power: bool = False          # the TV answers on the network and reports itself on
    art_mode: bool | None = None  # None = could not be read
    app_visible: bool = False    # our dashboard app is in the foreground

    def as_dict(self) -> dict:
        return {"power": self.power, "art_mode": self.art_mode, "app_visible": self.app_visible}


class AppMissing(Exception):
    """The dashboard app is not installed (typically after a firmware update)."""


def wake_on_lan(mac: str, broadcast: str = "255.255.255.255") -> None:
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError("MAC address must have six bytes")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(b"\xff" * 6 + raw * 16, (broadcast, 9))


class FrameTV:
    def __init__(self, host: str, app_id: str, token_file: str, mac: str | None = None,
                 name: str = "Frame Ambient"):
        from samsungtvws import SamsungTVWS  # imported late so tests need no TV library

        self.app_id, self.mac = app_id, mac
        # Port 8002 is the secure channel; the TV shows an "allow" prompt once and the
        # token it hands back is stored in token_file.
        self.tv = SamsungTVWS(host=host, port=8002, token_file=token_file, name=name, timeout=8)
        self.art_deadline = 10.0

    def _art_call(self, what: str, call):
        """Runs `call(art_channel)` on a fresh art channel, giving up after art_deadline seconds.

        The socket timeout alone is not enough: the TV can keep the channel alive with
        pings and never answer, and the library replies to each ping and goes on waiting.
        On the deadline the connection is shut, which ends the waiting call."""
        art = self.tv.art()
        result: dict = {}

        def work():
            try:
                result["value"] = call(art)
            except Exception as exc:
                result["error"] = exc

        reader = threading.Thread(target=work, daemon=True)
        reader.start()
        reader.join(self.art_deadline)
        if reader.is_alive():
            connection = getattr(art, "connection", None)
            if connection is not None:
                try:
                    connection.shutdown()
                except Exception:
                    pass
            reader.join(2)
            raise TimeoutError(f"no answer to {what} within {self.art_deadline:g} s")
        if "error" in result:
            raise result["error"]
        return result.get("value")

    def _read_art_mode(self) -> bool:
        return str(self._art_call("the Art Mode question", lambda a: a.get_artmode())).lower() == "on"

    def state(self) -> TVState:
        try:
            info = self.tv.rest_device_info()
        except Exception as exc:
            log.debug("TV not reachable: %s", exc)
            return TVState(power=False)
        power = str(info.get("device", {}).get("PowerState", "on")).lower() == "on"
        state = TVState(power=power)
        if not power:
            return state  # in standby the art channel accepts the connection and never answers
        try:
            state.art_mode = self._read_art_mode()
        except Exception as exc:
            log.info("could not read Art Mode: %s", exc)
        try:
            app = self.tv.rest_app_status(self.app_id)
            state.app_visible = bool(app.get("visible")) and not state.art_mode
        except Exception:
            state.app_visible = False
        return state

    def launch_app(self) -> None:
        try:
            self._art_call("leaving Art Mode", lambda a: a.set_artmode(False))
        except Exception as exc:
            log.warning("could not leave Art Mode: %s", exc)
        try:
            self.tv.rest_app_run(self.app_id)
        except Exception as exc:
            if "404" in str(exc) or "not found" in str(exc).lower():
                raise AppMissing(str(exc)) from exc
            raise

    def art_on(self) -> None:
        try:
            self.tv.rest_app_close(self.app_id)
        except Exception as exc:
            log.debug("could not close the app first: %s", exc)
        self._art_call("switching to Art Mode", lambda a: a.set_artmode(True))

    def upload_art(self, data: bytes, file_type: str) -> str:
        """Puts a picture in the Frame's art store; returns the id the TV gives it.
        file_type is "jpeg" or "png". Not yet run on a real TV."""
        return self.tv.art().upload(data, matte="none", file_type=file_type)

    def select_art(self, content_id: str) -> None:
        """Shows an uploaded picture. Only called while the TV is in Art Mode."""
        self._art_call("selecting a picture", lambda a: a.select_image(content_id, show=True))

    def power_off(self) -> None:
        self.tv.hold_key("KEY_POWER", 3)  # a long press turns a Frame fully off

    def wake(self) -> None:
        if self.mac:
            wake_on_lan(self.mac)

    # Art pictures ("briefing as art"). Never run on a real TV: the art interface is unofficial.
    def current_art(self) -> str | None:
        cur = self._art_call("which picture shows", lambda a: a.get_current()) or {}
        return cur.get("content_id")

    def art_upload(self, png: bytes) -> str:
        return self.tv.art().upload(png, file_type="PNG", matte="none")

    def art_select(self, content_id: str) -> None:
        self._art_call("selecting a picture", lambda a: a.select_image(content_id, show=True))

    def art_delete(self, content_id: str) -> None:
        self._art_call("deleting a picture", lambda a: a.delete(content_id))


class MockTV:
    """An in-memory TV that behaves like a Frame for the cases the controller cares about."""

    def __init__(self, power=True, art_mode=True, app_visible=False, installed=True):
        self._s = TVState(power, art_mode, app_visible)
        self.installed = installed
        self.calls: list[str] = []

    def state(self) -> TVState:
        return TVState(**self._s.__dict__)

    def launch_app(self) -> None:
        self.calls.append("launch_app")
        if not self.installed:
            raise AppMissing("app not installed")
        self._s = TVState(True, False, True)

    def art_on(self) -> None:
        self.calls.append("art_on")
        self._s = TVState(True, True, False)

    def upload_art(self, data: bytes, file_type: str) -> str:
        self.calls.append("upload_art")
        self.art_store = getattr(self, "art_store", {})
        content_id = f"MY_F{len(self.art_store) + 1:04d}"
        self.art_store[content_id] = (file_type, data)
        return content_id

    def select_art(self, content_id: str) -> None:
        self.calls.append("select_art")
        if content_id not in getattr(self, "art_store", {}):
            raise KeyError(content_id)       # like a TV that no longer has the picture
        self.selected_art = content_id

    def power_off(self) -> None:
        self.calls.append("power_off")
        self._s = TVState(False, None, False)

    def wake(self) -> None:
        self.calls.append("wake")
        self._s = TVState(True, True, False)

    # art pictures: a dict of content id -> bytes, plus which one is showing
    def _art(self):
        if not hasattr(self, "art"):
            self.art, self.shown, self.counter = {"MY-F0001": b"rotation"}, "MY-F0001", 1
        return self.art

    def current_art(self) -> str | None:
        self._art()
        return self.shown

    def art_upload(self, png: bytes) -> str:
        self._art()
        self.counter += 1
        cid = f"MY-F{self.counter:04d}"
        self.art[cid] = png
        self.calls.append("art_upload")
        return cid

    def art_select(self, content_id: str) -> None:
        if content_id not in self._art():
            raise KeyError(content_id)
        self.shown = content_id
        self.calls.append("art_select")

    def art_delete(self, content_id: str) -> None:
        self._art().pop(content_id, None)
        self.calls.append("art_delete")
