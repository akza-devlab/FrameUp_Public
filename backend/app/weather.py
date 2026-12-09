"""Open-Meteo fetch (free, no key), plus the trimmed view the screen needs."""
import math
import time as _time
from datetime import date, datetime, timedelta

import httpx

from .settings import Settings

URL = "https://api.open-meteo.com/v1/forecast"
TTL = 15 * 60

# WMO weather code -> (icon, English, German)
WMO = {
    0: ("clear", "Clear", "Klar"), 1: ("clear", "Mostly clear", "Überwiegend klar"),
    2: ("partly", "Partly cloudy", "Teils bewölkt"), 3: ("cloud", "Cloudy", "Bewölkt"),
    45: ("fog", "Fog", "Nebel"), 48: ("fog", "Freezing fog", "Reifnebel"),
    51: ("drizzle", "Light drizzle", "Leichter Nieselregen"), 53: ("drizzle", "Drizzle", "Nieselregen"),
    55: ("drizzle", "Heavy drizzle", "Starker Nieselregen"),
    56: ("drizzle", "Freezing drizzle", "Gefrierender Nieselregen"),
    57: ("drizzle", "Freezing drizzle", "Gefrierender Nieselregen"),
    61: ("rain", "Light rain", "Leichter Regen"), 63: ("rain", "Rain", "Regen"),
    65: ("rain", "Heavy rain", "Starker Regen"),
    66: ("rain", "Freezing rain", "Gefrierender Regen"), 67: ("rain", "Freezing rain", "Gefrierender Regen"),
    71: ("snow", "Light snow", "Leichter Schneefall"), 73: ("snow", "Snow", "Schneefall"),
    75: ("snow", "Heavy snow", "Starker Schneefall"), 77: ("snow", "Snow grains", "Schneegriesel"),
    80: ("rain", "Showers", "Schauer"), 81: ("rain", "Showers", "Schauer"),
    82: ("rain", "Heavy showers", "Starke Schauer"),
    85: ("snow", "Snow showers", "Schneeschauer"), 86: ("snow", "Snow showers", "Schneeschauer"),
    95: ("thunder", "Thunderstorm", "Gewitter"), 96: ("thunder", "Thunderstorm with hail", "Gewitter mit Hagel"),
    99: ("thunder", "Thunderstorm with hail", "Gewitter mit Hagel"),
}
WET = {"drizzle", "rain", "snow", "thunder"}
PART = {
    "en": ["night", "morning", "afternoon", "evening"],
    "de": ["in der Nacht", "am Vormittag", "am Nachmittag", "am Abend"],
}
FROM = {"en": "{what} from {when}", "de": "{what} {when}"}
THE = {"en": "the ", "de": ""}


def describe(code: int, lang: str, is_day: bool = True) -> tuple[str, str]:
    icon, en, de = WMO.get(int(code), ("cloud", "Cloudy", "Bewölkt"))
    if not is_day and icon in ("clear", "partly"):
        icon += "-night"
    return icon, de if lang == "de" else en


class WeatherCache:
    def __init__(self, demo: bool = False):
        self.demo = demo
        self.raw: dict | None = None
        self.key = None
        self.fetched = 0.0
        self.error: str | None = None

    async def get(self, s: Settings) -> dict | None:
        key = (s.location.latitude, s.location.longitude, s.location.timezone, s.units)
        if self.raw and key == self.key and _time.time() - self.fetched < TTL:
            return self.raw
        if self.demo:
            self.raw, self.key, self.fetched = demo_weather(s), key, _time.time()
            return self.raw
        params = {
            # about a kilometre is plenty for weather; the exact spot stays here
            "latitude": round(key[0], 2), "longitude": round(key[1], 2), "timezone": key[2], "forecast_days": 3,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,wind_gusts_10m,is_day",
            "hourly": "temperature_2m,apparent_temperature,precipitation_probability,weather_code,"
                      "wind_gusts_10m,uv_index,is_day",
            "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max,"
                     "precipitation_probability_max,weather_code",
        }
        if s.units == "imperial":
            params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(URL, params=params)
                r.raise_for_status()
                self.raw, self.key, self.fetched, self.error = r.json(), key, _time.time(), None
        except Exception as exc:  # keep the last good data
            self.error = _plain_error(exc)
            if key != self.key:
                self.raw = None
        return self.raw


def hourly_rows(raw: dict) -> list[dict]:
    h = raw["hourly"]
    return [
        {
            "t": datetime.fromisoformat(h["time"][i]),
            "temp": h["temperature_2m"][i],
            "feels": h["apparent_temperature"][i],
            "rain": h["precipitation_probability"][i] or 0,
            "code": h["weather_code"][i],
            "gust": h["wind_gusts_10m"][i] or 0,
            "uv": h["uv_index"][i] or 0,
            "is_day": bool(h["is_day"][i]),
        }
        for i in range(len(h["time"]))
    ]


def _r(v):
    return None if v is None else int(round(v))


def weather_view(raw: dict, s: Settings, at: datetime, target: date, live: bool) -> dict:
    """`at` is the moment the screen is for; `target` the day it describes."""
    lang = s.language
    rows = hourly_rows(raw)
    at_naive = at.replace(tzinfo=None)
    forecast = target != at.date()
    start = datetime.combine(target, datetime.min.time()).replace(hour=7) if forecast \
        else at_naive.replace(minute=0, second=0, microsecond=0)
    strip = [r for r in rows if r["t"] >= start][:12]

    if live and not forecast:
        c = raw["current"]
        now = {"temp": c["temperature_2m"], "feels": c["apparent_temperature"], "code": c["weather_code"],
               "wind": c["wind_speed_10m"], "gust": c["wind_gusts_10m"], "is_day": bool(c["is_day"])}
    else:
        ref = start.replace(hour=8) if forecast else start
        r = next((r for r in rows if r["t"] >= ref), rows[-1])
        now = {**r, "wind": None}
    icon, text = describe(now["code"], lang, now["is_day"])

    # "Cloudy, rain from the afternoon": the first wet spell later in the strip.
    if icon.split("-")[0] not in WET:
        for r in strip[1:]:
            w_icon, w_text = describe(r["code"], lang)
            if w_icon in WET and r["rain"] >= 30:
                part = PART[lang][min(r["t"].hour // 6, 3)]
                when = part if lang == "de" else THE[lang] + part
                text = f"{text}, " + FROM[lang].format(what=w_text.lower() if lang == "en" else w_text, when=when)
                break

    d = raw["daily"]
    idx = d["time"].index(target.isoformat()) if target.isoformat() in d["time"] else 0
    return {
        "forecast": forecast,
        "icon": icon,
        "summary": text,
        "now": _r(now["temp"]),
        "feels_like": _r(now["feels"]),
        "high": _r(d["temperature_2m_max"][idx]),
        "low": _r(d["temperature_2m_min"][idx]),
        "wind": _r(now.get("wind")),
        "gust": _r(now.get("gust")),
        "wind_unit": "mph" if s.units == "imperial" else "km/h",
        "temp_unit": "°F" if s.units == "imperial" else "°C",
        "sunrise": d["sunrise"][idx][11:16],
        "sunset": d["sunset"][idx][11:16],
        "uv_max": _r(d["uv_index_max"][idx]),
        "hourly": [
            {"time": r["t"].strftime("%H:%M"), "temp": _r(r["temp"]), "rain": _r(r["rain"]),
             "icon": describe(r["code"], lang, r["is_day"])[0]}
            for r in strip
        ],
    }


def demo_weather(s: Settings) -> dict:
    """A plausible cold, turning-wet day in Open-Meteo's own shape (FRAME_DEMO=1)."""
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo(s.location.timezone)).date()
    f = (lambda c: c * 9 / 5 + 32) if s.units == "imperial" else (lambda c: c)
    times, temp, feels, rain, code, gust, uv, is_day = [], [], [], [], [], [], [], []
    for d in range(3):
        for h in range(24):
            t = 4 + 3.5 * math.sin((h - 9) / 24 * 2 * math.pi) - d
            wet = 15 <= h <= 21
            times.append(f"{(today + timedelta(days=d)).isoformat()}T{h:02d}:00")
            temp.append(round(f(t), 1))
            feels.append(round(f(t - 3), 1))
            rain.append(70 if wet else (25 if h in (13, 14, 22) else 8))
            code.append(63 if wet else (3 if h > 10 else 2))
            gust.append(22 + (20 if wet else 0))
            uv.append(max(0, round(2 * math.sin((h - 7) / 9 * math.pi), 1)) if 7 <= h <= 16 else 0)
            is_day.append(1 if 7 <= h < 16 else 0)
    days = [(today + timedelta(days=d)).isoformat() for d in range(3)]
    hour = datetime.now(ZoneInfo(s.location.timezone)).hour
    return {
        "current": {"temperature_2m": temp[hour], "apparent_temperature": feels[hour], "weather_code": code[hour],
                    "wind_speed_10m": 14, "wind_gusts_10m": gust[hour], "is_day": is_day[hour]},
        "hourly": {"time": times, "temperature_2m": temp, "apparent_temperature": feels,
                   "precipitation_probability": rain, "weather_code": code, "wind_gusts_10m": gust,
                   "uv_index": uv, "is_day": is_day},
        "daily": {"time": days, "temperature_2m_max": [f(7 - d) for d in range(3)],
                  "temperature_2m_min": [f(1 - d) for d in range(3)],
                  "sunrise": [f"{d}T07:15" for d in days], "sunset": [f"{d}T16:12" for d in days],
                  "uv_index_max": [2, 2, 2], "precipitation_probability_max": [70, 70, 70],
                  "weather_code": [63, 63, 63]},
    }


def _plain_error(exc: Exception) -> str:
    """What went wrong, without the request URL (it carries the location)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Open-Meteo answered with an error ({exc.response.status_code})."
    if isinstance(exc, httpx.TimeoutException):
        return "Open-Meteo did not answer in time."
    if isinstance(exc, httpx.TransportError):
        return "Open-Meteo could not be reached."
    return f"The weather could not be read ({type(exc).__name__})."
