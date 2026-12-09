"""What to wear: rules only, so the advice stays predictable.

The feels-like temperature picks a band; rain, wind and sun add items.
"""
from datetime import date, datetime

from .settings import Settings

TEXT = {
    "en": {
        "umbrella": "Take an umbrella", "umbrella_after": "Take an umbrella after {t}",
        "wind": "Windproof layer", "sun": "Sunglasses and sun cream",
    },
    "de": {
        "umbrella": "Regenschirm mitnehmen", "umbrella_after": "Ab {t} Regenschirm mitnehmen",
        "wind": "Winddichte Schicht", "sun": "Sonnenbrille und Sonnencreme",
    },
}


def advise(s: Settings, rows: list[dict], at: datetime, target: date, fallback_feels: float | None) -> dict | None:
    c = s.clothing
    at_naive = at.replace(tzinfo=None)
    day = [r for r in rows if r["t"].date() == target and c.day_start <= r["t"].hour < c.day_end]
    if target == at.date():
        day = [r for r in day if r["t"].hour >= at_naive.hour]
    if day:
        feels = min(r["feels"] for r in day)
    elif fallback_feels is not None:
        feels = fallback_feels
    else:
        return None

    ranked = sorted((b for b in c.bands if b.below is not None), key=lambda b: b.below)
    band = next((b for b in ranked if feels < b.below), None) \
        or next((b for b in c.bands if b.below is None), c.bands[-1])
    t = TEXT[s.language]
    parts, icons = [band.text.rstrip(".")], list(band.icons)

    wet = [r for r in day if r["rain"] >= c.rain_pct]
    if wet:
        first = wet[0]["t"]
        later = day and (first - day[0]["t"]).total_seconds() >= 2 * 3600
        parts.append(t["umbrella_after"].format(t=first.strftime("%H:%M")) if later else t["umbrella"])
        icons.append("umbrella")
    if any(r["gust"] >= c.gust_kmh for r in day):
        parts.append(t["wind"])
        icons.append("windbreaker")
    if any(r["uv"] >= c.uv_index for r in day):
        parts.append(t["sun"])
        icons += ["sunglasses", "suncream"]

    seen: list[str] = []
    for i in icons:
        if i not in seen:
            seen.append(i)
    return {"text": ". ".join(parts) + ".", "icons": seen[:5], "feels_like": int(round(feels))}
