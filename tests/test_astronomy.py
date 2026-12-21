import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import caelus.astronomy as astronomy_module
from caelus.astronomy import astronomy_context, moon_phase_context


def test_reference_new_moon_is_identified() -> None:
    moon = moon_phase_context(datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc))

    assert moon["name"] == "New moon"
    assert moon["illumination"] == 0
    assert sum(item["active"] for item in moon["cycle"]) == 1


def test_half_cycle_is_full_moon() -> None:
    moon = moon_phase_context(datetime(2000, 1, 21, 12, 36, tzinfo=timezone.utc))

    assert moon["name"] == "Full moon"
    assert moon["illumination"] == 100


def test_local_moon_orientation_changes_with_observer_location() -> None:
    observed_at = datetime(2026, 8, 7, 3, 0, tzinfo=timezone.utc)
    northern = SimpleNamespace(
        timezone="America/Denver", location_name="Silver City", latitude=32.77, longitude=-108.28
    )
    southern = SimpleNamespace(
        timezone="Etc/GMT+7", location_name="Southern observer", latitude=-32.77, longitude=-108.28
    )

    north_view = astronomy_context(northern, observed_at)
    south_view = astronomy_context(southern, observed_at)

    assert 0 <= north_view["bright_limb_angle"] < 360
    assert abs(north_view["bright_limb_angle"] - south_view["bright_limb_angle"]) > 45
    assert 0 <= north_view["disk_rotation"] < 360
    assert len(north_view["cycle"]) == 8
    assert all("bright_limb_angle" in item for item in north_view["cycle"])
    assert all("disk_rotation" in item for item in north_view["cycle"])
    assert all("representative_date" in item for item in north_view["cycle"])


def test_astronomy_context_includes_local_daylight_duration() -> None:
    settings = SimpleNamespace(
        timezone="America/Denver", location_name="Silver City", latitude=32.77, longitude=-108.28
    )

    result = astronomy_context(settings, datetime(2026, 8, 7, 18, 0, tzinfo=timezone.utc))

    assert result["sunrise"] == "06:31"
    assert result["sunset"] == "20:05"
    assert result["daylight_duration"] == "13h 34m"
    assert result["daylight_hours"] == 13.57
    assert result["sunrise_display"] == "6:31 AM"
    assert result["solar_noon_display"].endswith(" PM")
    assert result["sunset_display"] == "8:05 PM"
    assert result["next_sunrise"] == "06:32"

    chart = result["day_sky"]
    assert chart["sun"]["x"] == 50  # Noon on the station clock.
    assert chart["sun"]["y"] < 50   # Above the plotted horizon.
    assert chart["events"]["sunrise"] < chart["events"]["solar_noon"] < chart["events"]["sunset"]
    assert len(chart["moon"]["path"].split()) == 145
    assert result["moonrise_display"].endswith((" AM", " PM"))

    timeline_start = datetime.fromisoformat(result["timeline_start_at"])
    timeline_sunset = datetime.fromisoformat(result["timeline_sunset_at"])
    timeline_end = datetime.fromisoformat(result["timeline_end_at"])
    assert timeline_start < timeline_sunset < timeline_end
    for event_key in ("timeline_moonrise_at", "timeline_moonset_at"):
        event = datetime.fromisoformat(result[event_key])
        assert timeline_start <= event <= timeline_end


def test_day_sky_spans_actual_elapsed_time_on_clock_change_day() -> None:
    settings = SimpleNamespace(
        timezone="America/Denver", location_name="Silver City", latitude=32.77, longitude=-108.28
    )
    result = astronomy_context(settings, datetime(2026, 11, 1, 19, tzinfo=timezone.utc))
    chart = result["day_sky"]
    assert len(chart["sun"]["path"].split()) == 151  # 25 hours at six intervals per hour.
    assert chart["sun"]["x"] == chart["moon"]["x"] == 51.94  # Noon is 13 elapsed hours after midnight.


@pytest.mark.parametrize(("month", "daylight_hours", "sun_is_up"), [(6, 24, True), (12, 0, False)])
def test_day_sky_plots_polar_days_without_sunrise_or_sunset(month, daylight_hours, sun_is_up) -> None:
    settings = SimpleNamespace(
        timezone="Europe/Oslo", location_name="Longyearbyen", latitude=78.22, longitude=15.65
    )
    result = astronomy_context(settings, datetime(2026, month, 21, 12, tzinfo=timezone.utc))
    assert result["daylight_hours"] == daylight_hours
    assert result["sun_is_up"] is sun_is_up
    assert result["sunrise_display"] == result["sunset_display"] == "—"
    assert {"sunrise", "sunset"}.isdisjoint(result["day_sky"]["events"])
    assert (result["day_sky"]["sun"]["y"] < 50) is sun_is_up
    assert result["day_sky"]["moon"]["path"]


def test_missing_twilight_does_not_blank_available_reykjavik_astronomy() -> None:
    settings = SimpleNamespace(
        timezone="Atlantic/Reykjavik",
        location_name="Reykjavik",
        latitude=64.1466,
        longitude=-21.9426,
    )

    result = astronomy_context(
        settings, datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
    )

    assert result["sunrise"] != "—"
    assert result["sunset"] != "—"
    assert result["moon_altitude"] is not None
    assert result["next_season_label"] != "Seasonal event unavailable"
    assert result["sun_is_up"] is True


def test_sunlight_context_includes_poles_season_and_eclipse_contract() -> None:
    settings = SimpleNamespace(
        timezone="America/Denver",
        location_name="Silver City",
        latitude=32.77,
        longitude=-108.28,
    )

    result = astronomy_context(
        settings, datetime(2026, 8, 10, 18, 0, tzinfo=timezone.utc)
    )

    assert result["north_pole_daylight"] == "24h 00m"
    assert result["south_pole_daylight"] == "0h 00m"
    assert result["next_season_label"] == "September Equinox"
    assert result["next_season_date"] == "Sep 22, 2026"
    assert result["next_equilux"] is None
    assert isinstance(result["next_eclipses"], list)
    assert len(result["next_eclipses"]) <= 3


@pytest.mark.parametrize(
    ("latitude", "longitude", "zone", "expected", "clock", "before_equinox"),
    [
        (32.77, -108.28, "America/Denver", "2027-03-16T19:21", "7:21 PM", True),
        (-33.87, 151.21, "Australia/Sydney", "2027-03-24T19:01", "7:01 PM", False),
        (5.0, 0.0, "UTC", "2027-02-25T18:13", "6:13 PM", True),
    ],
)
def test_march_equilux_uses_station_latitude_and_local_sunset(
    latitude, longitude, zone, expected, clock, before_equinox
) -> None:
    settings = SimpleNamespace(timezone=zone, location_name="Station", latitude=latitude, longitude=longitude)

    # The upcoming March equinox belongs to the next year.
    result = astronomy_context(settings, datetime(2026, 12, 25, tzinfo=timezone.utc))

    assert result["next_season_label"] == "March Equinox"
    equilux = result["next_equilux"]
    assert equilux["at"][:16] == expected
    assert equilux["time_display"] == clock
    assert equilux["before_equinox"] is before_equinox


@pytest.mark.parametrize("latitude", [0.0, 90.0])
def test_march_equinox_remains_available_without_a_local_equilux(latitude) -> None:
    settings = SimpleNamespace(timezone="UTC", location_name="Station", latitude=latitude, longitude=0.0)

    result = astronomy_context(settings, datetime(2027, 1, 1, tzinfo=timezone.utc))

    assert result["next_season_label"] == "March Equinox"
    assert result["next_equilux"] is None


def test_sunlight_context_reports_available_eclipse_details(monkeypatch) -> None:
    settings = SimpleNamespace(
        timezone="America/Denver",
        location_name="Silver City",
        latitude=32.77,
        longitude=-108.28,
    )
    eclipse = {
        "kind": "Partial lunar eclipse",
        "date": "Aug 27, 2026",
        "at": "2026-08-27T22:12:54-06:00",
    }
    monkeypatch.setattr(
        astronomy_module, "_skyfield_runtime_if_installed", lambda: (object(), object())
    )
    monkeypatch.setattr(
        astronomy_module, "_next_visible_eclipses", lambda *_args: [eclipse]
    )

    result = astronomy_context(
        settings, datetime(2026, 8, 12, 18, 0, tzinfo=timezone.utc)
    )

    assert result["eclipse_calculation_available"] is True
    assert result["next_eclipses"] == [eclipse]


def test_skyfield_uses_packaged_ephemeris_when_runtime_file_is_missing(
    monkeypatch, tmp_path
) -> None:
    packaged_data = tmp_path / "skyfield-data"
    packaged_data.mkdir()
    ephemeris = packaged_data / "de421.bsp"
    ephemeris.write_bytes(b"test ephemeris")
    fake_package = SimpleNamespace(
        get_skyfield_data_path=lambda: str(packaged_data)
    )
    monkeypatch.setattr(
        astronomy_module, "SKYFIELD_EPHEMERIS_PATH", tmp_path / "missing" / "de421.bsp"
    )
    monkeypatch.setitem(sys.modules, "skyfield_data", fake_package)
    astronomy_module._skyfield_ephemeris_path.cache_clear()

    try:
        assert astronomy_module._skyfield_ephemeris_path() == ephemeris
    finally:
        astronomy_module._skyfield_ephemeris_path.cache_clear()


def test_waxing_and_waning_local_views_have_opposite_light_polarity() -> None:
    settings = SimpleNamespace(
        timezone="America/Denver", location_name="Silver City", latitude=32.77, longitude=-108.28
    )

    result = astronomy_context(settings, datetime(2026, 8, 7, 18, 0, tzinfo=timezone.utc))
    waxing_crescent = result["cycle"][1]["bright_limb_angle"]
    waning_crescent = result["cycle"][7]["bright_limb_angle"]
    waxing_quarter = result["cycle"][2]["bright_limb_angle"]
    waning_quarter = result["cycle"][6]["bright_limb_angle"]

    crescent_separation = abs((waxing_crescent - waning_crescent + 180) % 360 - 180)
    quarter_separation = abs((waxing_quarter - waning_quarter + 180) % 360 - 180)
    assert crescent_separation > 120
    assert quarter_separation > 120


def test_lunar_timeline_has_four_previous_and_upcoming_named_events() -> None:
    settings = SimpleNamespace(
        timezone="America/Denver",
        location_name="Silver City",
        latitude=32.77,
        longitude=-108.28,
    )

    result = astronomy_context(
        settings, datetime(2026, 8, 9, 18, 0, tzinfo=timezone.utc)
    )

    previous = result["previous_phases"]
    upcoming = result["upcoming_phases"]
    assert len(previous) == 4
    assert len(upcoming) == 4
    assert [item["representative_date"] for item in previous] == sorted(
        item["representative_date"] for item in previous
    )
    assert [item["representative_date"] for item in upcoming] == sorted(
        item["representative_date"] for item in upcoming
    )
    assert previous[1]["name"] == "Buck Moon"
    assert all(item["representative_date"] < "2026-08-09" for item in previous)
    assert all(item["representative_date"] > "2026-08-09" for item in upcoming)
    assert all(
        {"date_label", "bright_limb_angle", "disk_rotation"}.issubset(item)
        for item in previous + upcoming
    )
