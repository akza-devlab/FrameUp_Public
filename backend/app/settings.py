"""Settings model, defaults and first-start loading from a YAML file."""
import os
import re
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, field_validator

PANELS = ["weather", "wear", "today", "upcoming", "messages"]
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _hhmm(v: str) -> str:
    if not HHMM.match(v):
        raise ValueError("time must be HH:MM (24 hour)")
    return v


class Location(BaseModel):
    name: str = "Vienna"
    latitude: float = Field(48.2082, ge=-90, le=90)
    longitude: float = Field(16.3738, ge=-180, le=180)
    timezone: str = "Europe/Vienna"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        ZoneInfo(v)
        return v


class Window(BaseModel):
    id: str
    name: str
    enabled: bool = True
    days: list[int] = Field(default_factory=lambda: list(range(7)))  # 0 = Monday
    start: str
    end: str
    day_offset: Literal[0, 1] = 0  # 1 = preview of tomorrow
    panels: list[str] = Field(default_factory=lambda: list(PANELS))

    _t = field_validator("start", "end")(_hhmm)

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))

    @field_validator("panels")
    @classmethod
    def _panels(cls, v):
        return [p for p in PANELS if p in v]


class Hours(BaseModel):
    enabled: bool = True
    start: str
    end: str
    _t = field_validator("start", "end")(_hhmm)


class Alerts(BaseModel):
    enabled: bool = False
    start: str = "07:00"
    end: str = "22:00"
    minutes: int = Field(10, ge=1, le=120)
    _t = field_validator("start", "end")(_hhmm)


class Calendar(BaseModel):
    id: str
    name: str
    url: str
    enabled: bool = True
    color: str = ""  # hex like #8fa9c4; empty = next colour from the dashboard palette


class Band(BaseModel):
    below: float | None = None  # feels-like upper bound; None = everything warmer
    text: str
    icons: list[str] = []


class Clothing(BaseModel):
    bands: list[Band]
    day_start: int = Field(7, ge=0, le=23)
    day_end: int = Field(19, ge=1, le=24)
    rain_pct: int = Field(40, ge=0, le=100)
    gust_kmh: float = Field(40, ge=0)
    uv_index: float = Field(6, ge=0)


class ArtRotation(BaseModel):
    enabled: bool = True          # off: the picture does not change by itself
    # "app": the FrameUp app shows the pictures between briefings and the TV stays in the app.
    # "samsung": the TV switches to Samsung's Art Mode and the controller sends the pictures there.
    show_in: Literal["app", "samsung"] = "app"
    # In the app: a mat around the picture, as in a real frame ("none": the picture fills the screen).
    mat: Literal["white", "warm", "very_warm", "grey", "black", "none"] = "white"
    interval_minutes: int = Field(60, ge=1, le=1440)
    order: Literal["in_turn", "shuffle"] = "in_turn"


class Settings(BaseModel):
    location: Location = Location()
    units: Literal["metric", "imperial"] = "metric"
    language: Literal["en", "de"] = "en"
    clock: Literal["24h", "12h"] = "24h"
    theme: Literal["warm", "ink", "sage", "midnight", "plum", "clay", "linen", "stone"] = "warm"
    windows: list[Window]
    quiet_hours: Hours = Hours(start="23:00", end="06:30")
    alerts: Alerts = Alerts()
    calendars: list[Calendar] = []
    hide_words: list[str] = ["private", "medical"]
    key_words: list[str] = ["flight", "trip", "birthday", "deadline", "flug", "reise", "geburtstag"]
    clothing: Clothing
    guest_mode: bool = False
    stale_minutes: int = Field(30, ge=1)
    art_fallback_minutes: int = Field(60, ge=1)
    # "app": switch the TV to the dashboard app during briefings (default).
    # "art": render the briefing as an image and show it as art, so the TV stays in Art Mode.
    briefing_display: Literal["app", "art"] = "app"
    art_push_minutes: int = Field(30, ge=1, le=1440)  # least time between two uploads to the TV
    art: ArtRotation = ArtRotation()


BANDS = {
    "en": [
        (0, "Winter coat, hat, scarf and gloves", ["coat", "hat", "scarf", "gloves"]),
        (8, "Warm coat and scarf", ["coat", "scarf"]),
        (15, "Light jacket or jumper", ["jacket"]),
        (22, "Long sleeves, no jacket needed", ["longsleeve"]),
        (None, "Light clothes", ["tshirt"]),
    ],
    "de": [
        (0, "Wintermantel, Haube, Schal und Handschuhe", ["coat", "hat", "scarf", "gloves"]),
        (8, "Warmer Mantel und Schal", ["coat", "scarf"]),
        (15, "Leichte Jacke oder Pullover", ["jacket"]),
        (22, "Lange Ärmel, keine Jacke nötig", ["longsleeve"]),
        (None, "Leichte Kleidung", ["tshirt"]),
    ],
}


def defaults(language: str = "en") -> dict:
    lang = language if language in BANDS else "en"
    return {
        "language": lang,
        "windows": [
            {"id": "morning", "name": "Morning", "days": [0, 1, 2, 3, 4],
             "start": "06:45", "end": "08:30", "day_offset": 0},
            {"id": "evening", "name": "Evening", "days": [0, 1, 2, 3, 4, 5, 6],
             "start": "18:00", "end": "19:00", "day_offset": 1},
        ],
        "clothing": {"bands": [{"below": b, "text": t, "icons": i} for b, t, i in BANDS[lang]]},
    }


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def initial_settings() -> Settings:
    """Defaults, overlaid with the YAML file named by FRAME_CONFIG if present."""
    extra = {}
    path = os.environ.get("FRAME_CONFIG", "config.yaml")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            extra = yaml.safe_load(f) or {}
    return Settings.model_validate(_merge(defaults(extra.get("language", "en")), extra))
