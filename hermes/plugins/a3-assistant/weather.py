"""Weather forecast from Open-Meteo (no API key). Standard library only.

API docs: https://open-meteo.com/en/docs and https://open-meteo.com/en/docs/geocoding-api
"""
import json
import urllib.parse
import urllib.request

# WMO weather interpretation codes, as listed in the Open-Meteo docs.
WMO = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "rime fog",
       51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers",
       81: "showers", 82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
       95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}


def _get(url, timeout=20):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def geocode(city):
    q = urllib.parse.urlencode({"name": city, "count": 1, "language": "en", "format": "json"})
    res = _get(f"https://geocoding-api.open-meteo.com/v1/search?{q}").get("results") or []
    if not res:
        raise ValueError(f"city not found: {city}")
    r = res[0]
    return r["latitude"], r["longitude"], r.get("timezone") or "auto", f"{r['name']}, {r.get('admin1') or r.get('country', '')}"


def forecast(city="Los Angeles", days=2):
    lat, lon, tz, label = geocode(city)
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": tz, "forecast_days": max(1, min(int(days), 7)),
        "temperature_unit": "fahrenheit", "precipitation_unit": "inch",
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    d = _get(f"https://api.open-meteo.com/v1/forecast?{q}")
    cur, daily = d.get("current", {}), d.get("daily", {})
    out = {"location": label, "units": "°F",
           "current": {"time": cur.get("time"), "temperature": cur.get("temperature_2m"),
                       "conditions": WMO.get(cur.get("weather_code"), "unknown")},
           "daily": []}
    for i, day in enumerate(daily.get("time", [])):
        out["daily"].append({"date": day, "conditions": WMO.get(daily["weather_code"][i], "unknown"),
                             "high": daily["temperature_2m_max"][i], "low": daily["temperature_2m_min"][i],
                             "precipitation_chance_pct": daily["precipitation_probability_max"][i]})
    return out
