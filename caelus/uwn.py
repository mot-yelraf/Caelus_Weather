"""Read Universal Weather Node's public station API v1 over the LAN."""

import logging
import math
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import uuid4

import requests

from caelus.observations import AdapterStatus, ChannelCapability, Observation, RainPolicy
from caelus.settings import AppSettings, validate_gateway_url
from caelus.station import save_settings_changes
from caelus.units import INCH_TO_MM, INHG_TO_HPA, MPH_TO_KMH

logger = logging.getLogger(__name__)

UNIT_FIELDS = {
    "temp": ("tempUnit", {"C": 1.8, "F": 1.0}),
    "pressure": ("pressureUnit", {"hPa": 1 / INHG_TO_HPA, "inHg": 1.0}),
    "wind": ("windUnit", {"m/s": 3.6 / MPH_TO_KMH, "km/h": 1 / MPH_TO_KMH, "mph": 1.0}),
    "rain": ("rainUnit", {"mm": 1 / INCH_TO_MM, "in": 1.0}),
    "rainRate": ("rainRateUnit", {"mm/h": 1 / INCH_TO_MM, "in/h": 1.0}),
}
STATION_FIELDS = {
    "temperature": ("temp", "temp"),
    "dew_point": ("dewPoint", "temp"),
    "humidity": ("humidityPct", ""),
    "pressure": ("pressureQnh", "pressure"),
    "absolute_pressure": ("pressureAbs", "pressure"),
    "wind_speed": ("windSpeed", "wind"),
    "wind_gust": ("windGust", "wind"),
    "daily_max_wind": ("gustMaxToday", "wind"),
    "wind_dir": ("windDirDeg", ""),
    "rain_rate": ("rainRate", "rainRate"),
    "rain_total": ("rainToday", "rain"),
    "rain_event": ("rainEvent", "rain"),
    "rain_week": ("rainWeek", "rain"),
    "rain_month": ("rainMonth", "rain"),
    "rain_year": ("rainYear", "rain"),
    "uv": ("uvIndex", ""),
    "light_intensity": ("lightLux", ""),
}
CURRENT_FIELDS = ("temperature", "humidity", "pressure", "absolute_pressure",
                  "wind_speed", "wind_gust", "wind_dir", "rain_rate", "uv", "light_intensity")


def validate_uwn_url(value: Any) -> str:
    """Accept a UWN HTTP(S) origin, including a .local hostname or explicit port."""
    if isinstance(value, str):
        if not value.strip():
            return ""
        try:
            url = validate_gateway_url(value)
            parts = urlsplit(url)
            parts.port  # reject invalid ports before making a request
            if parts.path in {"", "/"} and "?" not in url and "#" not in url and not any(
                char.isspace() or ord(char) < 32 or char == "\\" for char in value.strip()
            ):
                return url.rstrip("/")
        except ValueError:
            pass
    raise ValueError("Enter a UWN base URL such as http://weathernode-a1b2c3.local.")


def number(value: Any) -> float | None:
    """Accept finite UWN JSON numbers, including valid zero readings."""
    try:
        return value if type(value) in (float, int) and math.isfinite(value) else None
    except OverflowError:
        return None


def measurement(data: dict, units: dict, key: str, quantity: str) -> float | None:
    """Convert a UWN field to Caelus storage units using the API's unit labels."""
    value = number(data.get(key))
    if value is None or not quantity:
        return value
    unit_key, factors = UNIT_FIELDS[quantity]
    unit = data.get(unit_key, units.get(quantity))
    factor = factors.get(unit) if isinstance(unit, str) else None
    if factor is None:
        return None
    return value * factor + (32.0 if quantity == "temp" and unit == "C" else 0.0)


class UniversalWeatherNode:
    """Read a single configured UWN location without managing its sensor inventory."""

    def __init__(self, settings: AppSettings, session: Any = requests) -> None:
        self.settings = settings
        self.session = session
        self._url = ""
        self._info: dict = {}
        self._next_read = 0.0
        self._last_weather: float | None = None
        self._connected = False
        self._battery = "UNKNOWN"
        self._error = ""

    @property
    def station_id(self) -> str:
        """Show the last six characters of Caelus's saved UUID."""
        uuid = self.settings.uwn_uuid
        return f"UWN-{uuid[-6:].upper()}" if uuid else ""

    def _get(self, url: str, path: str) -> dict:
        try:
            response = self.session.get(url + path, timeout=(3, 5), allow_redirects=False)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("unexpected HTTP status")
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ValueError("Could not read UWN. Check the address and that the node's web API is enabled.") from exc
        if not isinstance(data, dict) or type(data.get("apiVersion")) is not int or data["apiVersion"] != 1:
            raise ValueError("Universal Weather Node API v1 is required.")
        return data

    def _read_info(self, url: str) -> dict:
        info = self._get(url, "/api/info")
        device, firmware, hardware, cycle, units = (
            info.get(key) for key in ("device", "firmware", "hardware", "measurement", "units")
        )
        if (
            not all(isinstance(item, dict) for item in (device, firmware, hardware, cycle, units))
            or hardware.get("board") not in ("V3", "V4", "V4-R8")
            or not isinstance(device.get("hostname"), str) or not device["hostname"]
            or not isinstance(firmware.get("version"), str) or not firmware["version"]
            or type(cycle.get("cycleSec")) is not int or not 1 <= cycle["cycleSec"] <= 0xFFFFFFFF
        ):
            raise ValueError("The address did not return valid Universal Weather Node device information.")
        return info

    def _set_endpoint(self, url: str, info: dict) -> None:
        self._url, self._info = url, info
        self._next_read = 0.0
        self._last_weather = None
        self._connected = bool(info)
        self._battery = "UNKNOWN"
        self._error = ""

    def configure(self, url: str, enabled: bool, interval: int, lock: Any) -> None:
        """Check the public device endpoint and save the connection atomically."""
        if enabled and not url:
            raise ValueError("Enter the UWN base URL before enabling acquisition.")
        with lock:
            info = self._read_info(url) if enabled else {}
            same_node = (
                enabled and url == self._url
                and self._info.get("device", {}).get("hostname") == info["device"]["hostname"]
            )
            uuid = self.settings.uwn_uuid or (str(uuid4()) if enabled else "")
            save_settings_changes(self.settings, {
                "uwn_url": url, "uwn_enabled": enabled,
                "uwn_uuid": uuid, "uwn_poll_interval_seconds": interval,
            }, lock)
            if same_node:
                self._info = info
            else:
                self._set_endpoint(url, info)

    def read(self) -> Observation | None:
        """Read the completed measurement cycle and honor the node's next-cycle hint."""
        if not self.settings.uwn_enabled:
            return None
        url = self.settings.uwn_url
        if url != self._url:
            self._set_endpoint(url, {})
        if monotonic() < self._next_read:
            return None
        try:
            if not url or not self.settings.uwn_uuid:
                raise ValueError("Save the Universal Weather Node connection in Station settings first.")
            if not self._info:
                self._info = self._read_info(url)
            data = self._get(url, "/api/data")
            countdown = number(data.get("nextCycleInSec"))
            if countdown is None or not 0 <= countdown <= 0xFFFFFFFF or not isinstance(data.get("status"), dict):
                raise ValueError("The node did not return valid Universal Weather Node station data.")
        except ValueError as exc:
            if self._error != str(exc):
                logger.warning("UWN acquisition failed: %s", exc)
            self._error = str(exc)
            self._connected = False
            self._last_weather = None
            self._info = {}
            self._next_read = monotonic() + 60
            return None

        tick = monotonic()
        now = datetime.now(timezone.utc)
        self._connected = True
        self._error = ""
        cycle = self._info["measurement"]["cycleSec"]
        # A longer countdown can appear after the node's cycle setting changes.
        self._next_read = tick + max(5, countdown, min(cycle, countdown + 2))
        units = self._info["units"]
        values = {key: measurement(data, units, *field) for key, field in STATION_FIELDS.items()}
        if not any(values[key] is not None for key in CURRENT_FIELDS):
            self._last_weather = None
            return None
        self._last_weather = tick
        battery_low = data.get("radioBatteryLow")
        self._battery = "LOW" if battery_low is True else "OK" if battery_low is False else "UNKNOWN"
        if values["wind_dir"] == 360:
            values["wind_dir"] = 0

        observed = now - timedelta(seconds=max(0, cycle - countdown))
        sources = data.get("sources")
        rain_source = sources.get("rain", "station") if isinstance(sources, dict) else "station"
        rain = measurement(data, units, "rainSinceStart", "rain")
        if rain is None or rain < 0 or rain_source == "none":
            return Observation(self._source_id(), observed, now, values)
        return Observation(
            self._source_id(), observed, now, values,
            rain=RainPolicy(kind="cumulative", channel_id=str(rain_source)),
            rain_counter=rain, rain_counter_at=observed,
        )

    def _source_id(self) -> str:
        hostname = self._info.get("device", {}).get("hostname", "")
        return f"uwn:{self.settings.uwn_uuid}:{self._url}:{hostname}"

    def capabilities(self) -> tuple[ChannelCapability, ...]:
        """Describe the station fields Caelus can read from API v1."""
        return (ChannelCapability("primary", (*STATION_FIELDS, "rain_increment")),)

    def status(self) -> AdapterStatus:
        """Report cached node metadata and observation health without network I/O."""
        enabled = self.settings.uwn_enabled
        connected = enabled and self._connected and self.settings.uwn_url == self._url
        info = self._info
        freshness_window = max(self.settings.uwn_poll_interval_seconds, info.get("measurement", {}).get("cycleSec", 0))
        last_weather = self._last_weather
        fresh = connected and last_weather is not None and monotonic() - last_weather <= 2 * freshness_window
        error = self._error
        return cast(AdapterStatus, {
            "enabled": enabled, "connected": connected, "observation_fresh": fresh,
            "state": "disabled" if not enabled else "online" if fresh else "offline" if error else "waiting",
            "source_id": self._source_id(), "station_id": self.station_id,
            "hostname": info.get("device", {}).get("hostname", ""),
            "firmware_version": info.get("firmware", {}).get("version", ""),
            "last_error": error if enabled else "",
            "station": {"reporting": fresh, "battery_status": self._battery if fresh else "UNKNOWN"},
            "sensors": [],
        })
