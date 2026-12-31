from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True)
class CityWeatherConfig:
    key: str
    name: str
    subtitle: str
    lat: float
    lon: float
    timezone: str
    temp_unit: str  # "fahrenheit" or "celsius"
    unit_symbol: str  # "°F" or "°C"


CITIES: list[CityWeatherConfig] = [
    CityWeatherConfig(
        key="boston",
        name="Boston",
        subtitle="MetroWest · MA",
        lat=42.2793,
        lon=-71.4162,
        timezone="America/New_York",
        temp_unit="fahrenheit",
        unit_symbol="°F",
    ),
    CityWeatherConfig(
        key="san_diego",
        name="San Diego",
        subtitle="California",
        lat=32.7157,
        lon=-117.1611,
        timezone="America/Los_Angeles",
        temp_unit="fahrenheit",
        unit_symbol="°F",
    ),
    CityWeatherConfig(
        key="singapore",
        name="Singapore",
        subtitle="SGT",
        lat=1.3521,
        lon=103.8198,
        timezone="Asia/Singapore",
        temp_unit="celsius",
        unit_symbol="°C",
    ),
]


# WMO weather interpretation codes -> (label, icon_key)
def _decode_wmo(code: int) -> tuple[str, str]:
    if code == 0:
        return ("Clear", "sun")
    if code in (1, 2):
        return ("Partly cloudy", "partly_cloudy")
    if code == 3:
        return ("Overcast", "cloud")
    if code in (45, 48):
        return ("Foggy", "fog")
    if code in (51, 53, 55, 56, 57):
        return ("Drizzle", "rain")
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        return ("Rain", "rain")
    if code in (71, 73, 75, 77, 85, 86):
        return ("Snow", "snow")
    if code in (95, 96, 99):
        return ("Thunderstorms", "storm")
    return ("Cloudy", "cloud")


def _format_hour_label(hour: int) -> str:
    if hour == 0:
        return "12a"
    if hour < 12:
        return f"{hour}a"
    if hour == 12:
        return "12p"
    return f"{hour - 12}p"


def _summarize_day(
    city: CityWeatherConfig,
    day_label: str,
    high_temp: int,
    low_temp: int,
    daytime_codes: list[int],
    daytime_precip: list[int],
    daytime_hours: list[int],
    max_wind: float,
) -> str:
    # Categorize sky/condition across waking day
    icons = [_decode_wmo(c)[1] for c in daytime_codes]
    storm_hours = [h for h, ic in zip(daytime_hours, icons) if ic == "storm"]
    snow_hours = [h for h, ic in zip(daytime_hours, icons) if ic == "snow"]
    rain_hours = [
        h
        for h, ic, p in zip(daytime_hours, icons, daytime_precip)
        if ic == "rain" or p >= 40
    ]

    max_precip = max(daytime_precip) if daytime_precip else 0

    def _window_phrase(hours: list[int]) -> str:
        if not hours:
            return ""
        first, last = min(hours), max(hours)
        if last <= 11:
            return "in the morning"
        if first >= 17:
            return "in the evening"
        if first >= 12:
            return "in the afternoon"
        if first <= 11 and last >= 17:
            return "on and off through the day"
        return f"around {_format_hour_label(first)}–{_format_hour_label(last)}"

    if storm_hours:
        lead = f"Thunderstorms possible {_window_phrase(storm_hours)}"
    elif snow_hours:
        lead = f"Snow expected {_window_phrase(snow_hours)}"
    elif rain_hours:
        strength = "Rain likely" if max_precip >= 60 else "Scattered showers possible"
        lead = f"{strength} {_window_phrase(rain_hours)}"
    else:
        sun_count = icons.count("sun")
        partly_count = icons.count("partly_cloudy")
        cloud_count = icons.count("cloud") + icons.count("fog")
        total = max(1, len(icons))
        if sun_count / total >= 0.65:
            lead = "Mostly sunny and dry"
        elif (sun_count + partly_count) / total >= 0.6:
            lead = "Partly sunny with dry conditions"
        elif icons.count("fog") >= 2:
            lead = "Foggy early, then overcast"
        else:
            lead = "Mostly cloudy and dry"

    wind_note = ""
    if city.temp_unit == "fahrenheit" and max_wind >= 18:
        wind_note = f", breezy ({round(max_wind)} mph)"
    elif city.temp_unit == "celsius" and max_wind >= 28:
        wind_note = f", breezy ({round(max_wind)} km/h)"

    when = day_label.lower() if day_label == "Today" else f"on {day_label}"
    if day_label == "Today" and lead.endswith(("in the morning", "in the afternoon", "in the evening")):
        lead = lead.replace("in the morning", "this morning").replace(
            "in the afternoon", "this afternoon"
        ).replace("in the evening", "this evening")
        when_part = ""
    else:
        when_part = f" {when}"

    return (
        f"{lead}{when_part}, high near {high_temp}{city.unit_symbol} "
        f"and low of {low_temp}{city.unit_symbol}{wind_note}."
    )


async def _fetch_city(client: httpx.AsyncClient, city: CityWeatherConfig) -> dict | None:
    wind_unit = "mph" if city.temp_unit == "fahrenheit" else "kmh"
    params = {
        "latitude": city.lat,
        "longitude": city.lon,
        "timezone": city.timezone,
        "temperature_unit": city.temp_unit,
        "wind_speed_unit": wind_unit,
        "forecast_days": 2,
        "hourly": "temperature_2m,precipitation_probability,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max",
    }
    try:
        resp = await client.get(OPEN_METEO_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"  [Weather] Failed for {city.name}: {exc}", file=sys.stderr)
        return None

    now_local = datetime.now(ZoneInfo(city.timezone))
    # If it is already evening locally (e.g. Singapore at 6-7 PM when Boston wakes up at 6 AM),
    # show tomorrow's full waking-day forecast so the hourly strip is actually useful ahead.
    day_index = 1 if now_local.hour >= 17 else 0
    target_date = (now_local + timedelta(days=day_index)).date()
    day_label = "Today" if day_index == 0 else target_date.strftime("%a")
    summary_day_label = "Today" if day_index == 0 else target_date.strftime("%A")

    daily = data.get("daily", {})
    high_temp = round(daily["temperature_2m_max"][day_index])
    low_temp = round(daily["temperature_2m_min"][day_index])
    daily_code = int(daily["weather_code"][day_index])
    _, daily_icon = _decode_wmo(daily_code)

    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    precips = hourly.get("precipitation_probability", [])
    codes = hourly.get("weather_code", [])
    winds = hourly.get("wind_speed_10m", [])

    # Collect hourly slots for the target local day (every 2 hours from 6 AM to 8 PM)
    target_prefix = target_date.isoformat()
    sample_hours = {6, 8, 10, 12, 14, 16, 18, 20}
    slots: list[dict] = []
    daytime_codes: list[int] = []
    daytime_precip: list[int] = []
    daytime_hours: list[int] = []
    max_wind = 0.0

    for t_str, temp, prec, code, wind in zip(times, temps, precips, codes, winds):
        if not t_str.startswith(target_prefix):
            continue
        hour = int(t_str[11:13])
        c_int = int(code)
        p_int = int(prec or 0)
        if 6 <= hour <= 21:
            daytime_codes.append(c_int)
            daytime_precip.append(p_int)
            daytime_hours.append(hour)
            if wind is not None and wind > max_wind:
                max_wind = float(wind)
        if hour in sample_hours:
            cond_label, icon_key = _decode_wmo(c_int)
            slots.append(
                {
                    "label": _format_hour_label(hour),
                    "temp": round(temp),
                    "icon": icon_key,
                    "condition": cond_label,
                    "precip_prob": p_int,
                }
            )

    summary = _summarize_day(
        city=city,
        day_label=summary_day_label,
        high_temp=high_temp,
        low_temp=low_temp,
        daytime_codes=daytime_codes or [daily_code],
        daytime_precip=daytime_precip or [0],
        daytime_hours=daytime_hours or [12],
        max_wind=max_wind,
    )

    return {
        "key": city.key,
        "name": city.name,
        "subtitle": city.subtitle,
        "day_label": day_label,
        "date": target_prefix,
        "unit": city.unit_symbol,
        "high": high_temp,
        "low": low_temp,
        "icon": daily_icon,
        "summary": summary,
        "hourly": slots,
    }


async def fetch_weather_async() -> list[dict]:
    async with httpx.AsyncClient(
        headers={"User-Agent": "MorningPaper/1.0 (+weather)"},
        timeout=12.0,
    ) as client:
        results = await asyncio.gather(*(_fetch_city(client, c) for c in CITIES))
    return [r for r in results if r is not None]


def fetch_weather() -> list[dict]:
    try:
        return asyncio.run(fetch_weather_async())
    except Exception as exc:
        print(f"[Weather] Unexpected error: {exc}", file=sys.stderr)
        return []
