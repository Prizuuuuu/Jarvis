"""Current weather from Open-Meteo (free, no API key).

Data sent: the configured city name (geocoding, once) and its coordinates. Nothing about the user's
vault or conversations. Location is never guessed: without `weather.city` (or coordinates) the
panel asks the user to configure it.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("jarvis.weather")

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather codes → (Spanish description, icon key used by the UI)
WMO: dict[int, tuple[str, str]] = {
    0: ("despejado", "sun"), 1: ("mayormente despejado", "sun"), 2: ("parcialmente nublado", "cloud-sun"),
    3: ("nublado", "cloud"), 45: ("niebla", "fog"), 48: ("niebla con escarcha", "fog"),
    51: ("llovizna ligera", "drizzle"), 53: ("llovizna", "drizzle"), 55: ("llovizna intensa", "drizzle"),
    61: ("lluvia ligera", "rain"), 63: ("lluvia", "rain"), 65: ("lluvia intensa", "rain"),
    71: ("nieve ligera", "snow"), 73: ("nieve", "snow"), 75: ("nieve intensa", "snow"),
    80: ("chubascos ligeros", "rain"), 81: ("chubascos", "rain"), 82: ("chubascos fuertes", "rain"),
    95: ("tormenta", "storm"), 96: ("tormenta con granizo", "storm"), 99: ("tormenta fuerte con granizo", "storm"),
}

Fetcher = Callable[[str, float], Any]


def _http_json(url: str, timeout: float) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-local/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class WeatherService:
    def __init__(
        self,
        city: str = "",
        latitude: float | None = None,
        longitude: float | None = None,
        *,
        language: str = "es",
        ttl_seconds: int = 900,
        fetch: Fetcher | None = None,
    ) -> None:
        self.city = city.strip()
        self.lat = latitude
        self.lon = longitude
        self.language = language
        self.ttl = ttl_seconds
        self._fetch = fetch or _http_json
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._place: str | None = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.city) or (self.lat is not None and self.lon is not None)

    def _resolve(self) -> tuple[float, float, str]:
        if self.lat is not None and self.lon is not None:
            return self.lat, self.lon, self._place or self.city or f"{self.lat:.2f}, {self.lon:.2f}"
        query = urllib.parse.urlencode({"name": self.city, "count": 1, "language": self.language, "format": "json"})
        data = self._fetch(f"{GEOCODE_URL}?{query}", 10)
        results = data.get("results") or []
        if not results:
            raise LookupError(f"city not found: {self.city}")
        top = results[0]
        self.lat, self.lon = float(top["latitude"]), float(top["longitude"])
        self._place = ", ".join(p for p in (top.get("name"), top.get("country_code")) if p)
        return self.lat, self.lon, self._place

    def current(self) -> dict[str, Any]:
        """Return the current weather, cached for `ttl` seconds. Raises on network errors."""
        if not self.configured:
            return {"configured": False}
        with self._lock:
            if self._cache and time.time() - self._cache[0] < self.ttl:
                return self._cache[1]
            lat, lon, place = self._resolve()
            query = urllib.parse.urlencode({
                "latitude": lat, "longitude": lon, "timezone": "auto", "wind_speed_unit": "ms",
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            })
            cur = self._fetch(f"{FORECAST_URL}?{query}", 10)["current"]
            desc, icon = WMO.get(int(cur.get("weather_code", -1)), ("—", "cloud"))
            result = {
                "configured": True, "place": place, "temperature": cur.get("temperature_2m"),
                "feels_like": cur.get("apparent_temperature"), "humidity": cur.get("relative_humidity_2m"),
                "wind": cur.get("wind_speed_10m"), "description": desc, "icon": icon, "updated": cur.get("time"),
            }
            self._cache = (time.time(), result)
            return result
