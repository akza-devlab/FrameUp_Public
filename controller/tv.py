"""Talking to the TV. `FrameTV` uses the unofficial local API through the
samsungtvws library; `MockTV` stands in for it in tests and dry runs."""
import logging
import socket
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
            state.art_mode = str(self.tv.art().get_artmode()).lower() == "on"
        except Exception as exc:
            log.debug("could not read Art Mode: %s", exc)
        try:
            app = self.tv.rest_app_status(self.app_id)
            state.app_visible = bool(app.get("visible")) and not state.art_mode
        except Exception:
            state.app_visible = False
        return state

    def launch_app(self) -> None:
        try:
            self.tv.art().set_artmode(False)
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
        self.tv.art().set_artmode(True)

    def power_off(self) -> None:
        self.tv.hold_key("KEY_POWER", 3)  # a long press turns a Frame fully off

    def wake(self) -> None:
        if self.mac:
            wake_on_lan(self.mac)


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

    def power_off(self) -> None:
        self.calls.append("power_off")
        self._s = TVState(False, None, False)

    def wake(self) -> None:
        self.calls.append("wake")
        self._s = TVState(True, True, False)
