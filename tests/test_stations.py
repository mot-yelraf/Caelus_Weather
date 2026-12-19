"""Keep simultaneous stations, settings and browser selections independent."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

from caelus.data_logger import DataLogger
from caelus.routes import register_routes
from caelus.settings import AppSettings
from caelus.station import EcowittStationSetup
from caelus.stations import build_stations, start_station, stop_station
from test_acurite import FakeTransport


@pytest.fixture
def app(tmp_path, monkeypatch):
    from threading import RLock

    monkeypatch.setattr(AppSettings, "settings_path", tmp_path / "settings.json")
    app = FastAPI()
    app.state.settings = AppSettings(
        gateway_enabled=True, acurite_enabled=True, use_ip_location=False
    )
    app.state.data_logger = DataLogger(str(tmp_path / "caelus.db"))
    app.state.station_lock = RLock()
    app.state.stations = build_stations(app, tmp_path)
    ecowitt = app.state.stations["ecowitt"]
    acurite = app.state.stations["acurite_usb"]
    ecowitt.adapter.gateway.fetch = lambda: {"tempf": 90, "hum": 50, "windsp": 0}
    acurite.adapter.transport = FakeTransport()
    app.state.weather_adapter = ecowitt.adapter
    app.state.gateway = ecowitt.adapter.gateway
    app.state.station_setup = EcowittStationSetup(
        app.state.settings, app.state.gateway, app.state.station_lock
    )
    app.state.poller = ecowitt.poller
    app.state.csrf_token = "test-token"
    app.state.templates = Jinja2Templates(
        directory=str(Path(__file__).resolve().parents[1] / "templates")
    )
    register_routes(app)
    ecowitt.poller.poll_once()
    acurite.adapter.sample_once()
    acurite.poller.poll_once()
    return app


def test_simultaneous_sources_keep_current_readings_exports_and_graphs_separate(app):
    client = TestClient(app)
    for key, expected in [("ecowitt", 90), ("acurite_usb", 68), ("ecowitt", 90)]:
        assert (
            client.get("/api/readings/current", params={"station": key}).json()[
                "reading"
            ]["temperature"]
            == expected
        )
        exported = client.get(
            "/export", params={"station": key, "format": "json"}
        ).json()
        assert len(exported) == 1 and exported[0]["temperature"] == expected
        assert (
            client.get("/api/metrics/24h", params={"station": key}).status_code == 200
        )
        assert (
            client.get(
                "/api/metrics/range", params={"station": key, "hours": 6}
            ).status_code
            == 200
        )
    assert app.state.stations["ecowitt"].data_logger.db_path.name == "caelus.db"
    assert app.state.stations["acurite_usb"].data_logger.db_path.name == "acurite.db"
    assert (
        client.get("/api/station/status?station=acurite_usb").json()["station"][
            "reporting"
        ]
        is True
    )
    assert (
        client.get("/api/ecowitt/status?station=acurite_usb")
        .json()["source_id"]
        .startswith("ecowitt:")
    )
    assert client.get("/api/readings/current?station=missing").status_code == 404
    assert client.get("/api/station/status?station=missing").status_code == 404
    assert {item["key"] for item in client.get("/api/stations").json()["stations"]} == {
        "ecowitt", "acurite_usb", "wmr100_usb", "davis_vue", "uwn"
    }


def test_current_tile_selection_is_independent_of_histories_and_exports(app):
    client = TestClient(app)
    response = client.get("/?station=acurite_usb")
    assert response.status_code == 200
    assert 'data-station-key="acurite_usb"' in response.text
    assert 'value="acurite_usb" selected' in response.text
    assert "format=csv&amp;station=ecowitt" in response.text
    assert 'data-station-history="ecowitt"' in response.text
    assert 'data-station-history="acurite_usb"' in response.text
    assert 'data-station-card="ecowitt"' in response.text
    assert 'data-station-card="acurite_usb"' in response.text
    assert 'data-station-key="ecowitt"' in client.get("/?station=ecowitt").text
    # Two tabs never share a global active-station setting or browser cookie.
    assert (
        client.get("/api/readings/current?station=acurite_usb").json()["reading"][
            "temperature"
        ]
        == 68
    )


def test_dashboard_picker_disables_only_stations_disabled_in_settings(app):
    client = TestClient(app)
    app.state.settings.wmr100_enabled = True
    assert not client.get("/api/station/status?station=wmr100_usb").json()["connected"]
    html = client.get("/?station=acurite_usb").text
    assert '<option value="ecowitt">Ecowitt</option>' in html
    assert '<option value="acurite_usb" selected>AcuRite</option>' in html
    assert '<option value="wmr100_usb">Oregon Scientific</option>' in html
    assert '<option value="davis_vue" disabled>Davis Vantage Vue</option>' in html
    assert '<option value="uwn" disabled>Universal Weather Node</option>' in html

    app.state.settings.acurite_enabled = False
    html = client.get("/?station=acurite_usb").text
    assert '<option value="acurite_usb" selected disabled>AcuRite</option>' in html
    assert 'data-reading-field="temperature">68.0' in html


def test_uwn_setup_and_polling_follow_public_api_v1(app, monkeypatch):
    from caelus import uwn

    client = TestClient(app)
    runtime = app.state.stations["uwn"]
    clock = [100.0]
    monkeypatch.setattr(uwn, "monotonic", lambda: clock[0])
    origin = "http://weathernode-a1b2c3.local"
    info = {
        "apiVersion": 1,
        "device": {"hostname": "weathernode-a1b2c3", "uptimeSec": 1000},
        "firmware": {"version": "4.1.6"},
        "hardware": {"board": "V4", "pcbRev": 0},
        "measurement": {"cycleSec": 60, "timeZone": "MST7MDT,M3.2.0,M11.1.0"},
        "units": {"temp": "C", "wind": "m/s", "pressure": "hPa", "rain": "mm", "rainRate": "mm/h"},
    }
    data = {
        "apiVersion": 1, "status": {"board": "V4"}, "nextCycleInSec": 25,
        "temp": 10, "tempUnit": "C", "humidityPct": 58, "windSpeed": 0,
        "windDirDeg": 360, "windGust": 7.2, "windUnit": "km/h",
        "pressureAbs": 850, "pressureQnh": 1012, "pressureUnit": "hPa",
        "rain": 0.254, "rainSinceStart": 25.4, "rainToday": 12.7,
        "rainRate": 0, "rainUnit": "mm", "lightLux": 830, "uvIndex": 0,
        "sources": {"rain": "radio:2400001C"}, "radioBatteryLow": False,
        "rfSensors": [{"model": "WS69", "temp": 50}],
    }
    calls = []

    def get(url, *, timeout, allow_redirects):
        assert timeout == (3, 5) and allow_redirects is False
        calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(info if url == origin + "/api/info" else data).encode()
        return response

    monkeypatch.setattr(runtime.adapter, "session", SimpleNamespace(get=get))
    path = "/api/stations/uwn/settings"
    payload = {"enabled": True, "base_url": origin + "/", "poll_interval_seconds": 60}
    assert client.post(path, json=payload).status_code == 403
    payload["csrf_token"] = "test-token"
    assert client.post(path, json=payload | {"base_url": origin + "/api/info"}).status_code == 422
    assert calls == []
    response = client.post(path, json=payload)
    assert response.status_code == 200 and response.json()["initial_reading_stored"]
    stored = AppSettings.load()
    name = "UWN-" + stored.uwn_uuid[-6:].upper()
    assert stored.uwn_enabled and stored.uwn_url == origin
    assert response.json()["name"] == name
    assert calls == [origin + "/api/info", origin + "/api/data"]
    assert runtime.data_logger.db_path.name == "uwn.db"
    latest = runtime.data_logger.get_latest()
    assert latest["temperature"] == 50
    assert latest["pressure"] == pytest.approx(29.884, abs=0.01)
    assert latest["wind_speed"] == latest["wind_dir"] == latest["uv"] == 0
    assert latest["wind_gust"] == pytest.approx(4.474, abs=0.001)
    assert latest["rain_total"] == pytest.approx(0.5)
    assert latest["rain_increment"] is None
    assert client.get("/api/station/status?station=uwn").json()["station_id"] == name
    assert client.get("/export?format=json&station=uwn").json()[0]["temperature"] == 50
    assert client.get("/export?format=json&station=ecowitt").json()[0]["temperature"] == 90
    assert f'<option value="uwn" selected>{name}</option>' in client.get("/?station=uwn").text

    assert runtime.poller.poll_once() is None
    assert len(calls) == 2
    clock[0] += 60
    data.update(rainSinceStart=25.908, rainToday=13.208, temp=50, tempUnit="F")
    assert runtime.poller.poll_once()["rain_increment"] == 0.02
    clock[0] += 60
    data.update(rainSinceStart=0.254)
    assert runtime.poller.poll_once().get("rain_increment") is None
    clock[0] += 60
    data.update(rainSinceStart=12.7, sources={"rain": "radio:2400002D"})
    assert runtime.poller.poll_once().get("rain_increment") is None

    assert client.post(path, json=payload | {"enabled": False}).status_code == 200
    assert AppSettings.load().uwn_uuid == stored.uwn_uuid
    assert runtime.poller.poll_once() is None
    info["apiVersion"] = 2
    assert client.post(path, json=payload).status_code == 422
    assert not AppSettings.load().uwn_enabled
    assert runtime.data_logger.get_latest()["temperature"] == 50


def test_uwn_reports_failed_requests_and_recovers_without_marking_missing_values_fresh(app, monkeypatch):
    from caelus import uwn

    runtime = app.state.stations["uwn"]
    settings = app.state.settings
    settings.uwn_enabled = True
    settings.uwn_url = "http://192.0.2.42"
    settings.uwn_uuid = "abcdef01-2345-4678-9abc-def123456789"
    clock = [100.0]
    monkeypatch.setattr(uwn, "monotonic", lambda: clock[0])
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        raise requests.ConnectionError("LAN unreachable")

    monkeypatch.setattr(runtime.adapter, "session", SimpleNamespace(get=get))
    assert runtime.poller.poll_once() is None
    assert runtime.adapter.status()["last_error"]
    assert runtime.poller.poll_once() is None and len(attempts) == 1
    clock[0] += 60
    responses = iter([
        {
            "apiVersion": 1, "device": {"hostname": "garden"}, "firmware": {"version": "4.1.6"},
            "hardware": {"board": "V4"}, "measurement": {"cycleSec": 30}, "units": {"temp": "F"},
        },
        {
            "apiVersion": 1, "status": {"board": "V4"}, "nextCycleInSec": 15,
            "rfSensors": [{"temp": 80, "ageSec": 600, "stale": ["temp"]}], "cpuTemp": 140,
        },
        {"apiVersion": 1, "status": {"board": "V4"}, "nextCycleInSec": 15, "temp": 45},
    ])
    monkeypatch.setattr(runtime.adapter, "_get", lambda *_: next(responses))
    assert runtime.poller.poll_once() is None
    status = runtime.adapter.status()
    assert status["connected"] and not status["observation_fresh"] and not status["last_error"]
    assert runtime.data_logger.get_latest() is None
    clock[0] += 60
    assert runtime.poller.poll_once()["temperature"] == 45


def test_each_station_connection_saves_its_own_fields_atomically(app):
    client = TestClient(app)
    response = client.post(
        "/api/stations/acurite_usb/settings",
        json={
            "csrf_token": "test-token",
            "enabled": False,
            "usb_serial": "console-1",
            "poll_interval_seconds": 120,
            "gateway_url": "http://ignored.local",
        },
    )
    assert response.status_code == 200
    assert app.state.settings.acurite_enabled is False
    assert app.state.settings.acurite_poll_interval_seconds == 120
    assert app.state.settings.gateway_enabled is True
    assert app.state.settings.gateway_url == "http://192.168.1.100"
    assert app.state.settings.poll_interval_seconds == 300
    assert AppSettings.load().acurite_usb_serial == "console-1"
    before = app.state.settings.__dict__.copy()
    response = client.post(
        "/api/stations/acurite_usb/settings",
        json={
            "csrf_token": "test-token",
            "enabled": True,
            "usb_serial": "changed",
            "poll_interval_seconds": 0,
        },
    )
    assert response.status_code == 422
    assert app.state.settings.__dict__ == before
    # Disabled stations retain their separate stored history.
    assert (
        client.get("/api/readings/current?station=acurite_usb").json()["reading"][
            "temperature"
        ]
        == 68
    )
    response = client.post(
        "/api/stations/ecowitt/settings",
        json={
            "csrf_token": "test-token",
            "enabled": False,
            "gateway_url": "http://192.0.2.1",
            "poll_interval_seconds": 180,
        },
    )
    assert response.status_code == 200
    assert app.state.settings.poll_interval_seconds == 180
    assert app.state.settings.acurite_poll_interval_seconds == 120
    assert (
        client.post(
            "/api/stations/acurite_usb/settings", json={"enabled": True}
        ).status_code
        == 403
    )


def test_station_lifecycles_are_independent(app):
    async def exercise():
        runtimes = list(app.state.stations.values())
        acurite = app.state.stations["acurite_usb"]
        # Use fake transport for Ecowitt status as well as measurements.
        app.state.settings.gateway_enabled = False
        for runtime in runtimes:
            await start_station(runtime)
        try:
            for runtime in runtimes:
                assert (
                    runtime.poller.task is not None and not runtime.poller.task.done()
                )
            assert acurite.adapter.task is not None
        finally:
            for runtime in reversed(runtimes):
                await asyncio.wait_for(stop_station(runtime), timeout=1)
        assert all(runtime.poller.task.done() for runtime in runtimes)
        assert acurite.adapter.task.done()

    asyncio.run(exercise())


def test_health_check_tracks_requested_station(app):
    class Task:
        def __init__(self, done):
            self.finished = done

        def done(self):
            return self.finished

        def cancelled(self):
            return False

        def exception(self):
            return None

    app.state.stations["ecowitt"].poller.task = Task(False)
    app.state.stations["acurite_usb"].poller.task = Task(True)
    client = TestClient(app)
    assert client.get("/healthz?station=ecowitt").status_code == 200
    assert client.get("/healthz?station=acurite_usb").status_code == 503


def test_existing_ecowitt_history_survives_station_wiring(tmp_path):
    logger = DataLogger(str(tmp_path / "caelus.db"))
    logger.log_reading(
        datetime.now(timezone.utc).replace(tzinfo=None), {"temperature": 45}
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=AppSettings(), data_logger=logger, station_lock=None
        )
    )
    stations = build_stations(app, tmp_path)
    assert stations["ecowitt"].data_logger.get_latest()["temperature"] == 45
    assert stations["acurite_usb"].data_logger.get_latest() is None


def test_all_station_cleanup_is_attempted_after_one_failure():
    from caelus.stations import stop_stations

    calls = []

    class Poller:
        async def stop(self):
            calls.append("poller")

    class Adapter:
        async def stop(self):
            calls.append("adapter")
            raise OSError("cleanup failure")

    class HealthyAdapter:
        async def stop(self):
            calls.append("healthy")

    runtimes = [
        SimpleNamespace(poller=Poller(), adapter=HealthyAdapter()),
        SimpleNamespace(poller=Poller(), adapter=Adapter()),
    ]

    async def exercise():
        with pytest.raises(BaseExceptionGroup):
            await stop_stations(runtimes)

    from builtins import BaseExceptionGroup

    asyncio.run(exercise())
    assert calls == ["poller", "adapter", "poller", "healthy"]


def test_wmr100_settings_current_exports_and_independent_history(app):
    from test_wmr100 import FakeTransport as WmrTransport
    settings = app.state.settings
    runtime = app.state.stations["wmr100_usb"]
    client = TestClient(app)
    assert client.post("/api/stations/wmr100_usb/settings", json={"enabled": True}).status_code == 403
    before = settings.__dict__.copy()
    invalid = client.post("/api/stations/wmr100_usb/settings", json={
        "csrf_token": "test-token", "enabled": True, "model": "WMR200",
        "poll_interval_seconds": 60})
    assert invalid.status_code == 422 and settings.__dict__ == before
    response = client.post("/api/stations/wmr100_usb/settings", json={
        "csrf_token": "test-token", "enabled": True, "model": "wmr100n",
        "usb_serial": "oregon", "poll_interval_seconds": 120,
        "acurite_enabled": False})
    assert response.status_code == 200
    assert settings.wmr100_model == "WMR100N" and settings.acurite_enabled
    assert settings.wmr100_poll_interval_seconds == runtime.poller.settings.poll_interval_seconds == 120
    assert AppSettings.load().wmr100_enabled
    runtime.adapter.transport = WmrTransport()
    runtime.adapter.sample_once()
    runtime.poller.poll_once()
    assert runtime.data_logger.db_path.name == "wmr100.db"
    assert client.get("/api/readings/current?station=wmr100_usb").json()["reading"]["temperature"] == 58.1
    assert client.get("/export?format=json&station=wmr100_usb").json()[0]["temperature"] == 58.1
    assert client.get("/api/readings/current?station=ecowitt").json()["reading"]["temperature"] == 90
    assert client.get("/api/readings/current?station=acurite_usb").json()["reading"]["temperature"] == 68
    html = client.get("/?station=wmr100_usb").text
    assert 'data-station-card="wmr100_usb"' in html and 'value="wmr100_usb" selected' in html
    assert "Recorded rain today" in html
    assert client.get("/api/station/capabilities?station=wmr100_usb").json()["units"]["wind_gust"] == "mph"
    response = client.post("/api/stations/wmr100_usb/settings", json={
        "csrf_token": "test-token", "enabled": False, "poll_interval_seconds": 120})
    assert response.status_code == 200
    assert runtime.adapter.read() is None
    assert runtime.data_logger.get_latest()["temperature"] == 58.1


def test_davis_settings_history_exports_and_atomic_validation(app):
    from dataclasses import replace
    from test_davis import FakeTransport as DavisTransport, snapshot
    client = TestClient(app)
    runtime = app.state.stations["davis_vue"]
    settings = app.state.settings
    assert client.post("/api/stations/davis_vue/settings", json={"enabled": True}).status_code == 403
    before = settings.__dict__.copy()
    for changes in ({"port": ""}, {"port": "socket://host:22222"}, {"port": "/dev/test-vue", "baud_rate": 115200},
                    {"port": "/dev/test-vue", "baud_rate": True}):
        reply = client.post("/api/stations/davis_vue/settings", json={
            "csrf_token": "test-token", "enabled": True, "poll_interval_seconds": 120, **changes})
        assert reply.status_code == 422 and settings.__dict__ == before
    response = client.post("/api/stations/davis_vue/settings", json={
        "csrf_token": "test-token", "enabled": True, "port": "/dev/test-vue", "baud_rate": 19200,
        "poll_interval_seconds": 120, "acurite_enabled": False})
    assert response.status_code == 200
    assert settings.davis_enabled and settings.acurite_enabled
    assert runtime.poller.settings.poll_interval_seconds == 120
    restored = AppSettings.load()
    assert restored.davis_port == "/dev/test-vue" and restored.davis_baud_rate == 19200
    assert restored.davis_poll_interval_seconds == 120
    runtime.adapter.transport = DavisTransport()
    runtime.adapter.sample_once()
    runtime.adapter.transport.current = replace(snapshot(102), values={**snapshot().values, "temperature": 64.2})
    runtime.adapter.sample_once()
    runtime.poller.poll_once()
    assert runtime.data_logger.db_path.name == "davis.db"
    assert client.get("/api/readings/current?station=davis_vue").json()["reading"]["temperature"] == 64.2
    assert client.get("/export?format=json&station=davis_vue").json()[0]["temperature"] == 64.2
    assert client.get("/api/station/status?station=davis_vue").json()["observation_fresh"]
    assert client.get("/api/station/capabilities?station=davis_vue").json()["units"]["wind_gust"] == "mph"
    html = client.get("/?station=davis_vue").text
    assert 'data-station-card="davis_vue"' in html and 'value="davis_vue" selected' in html
    export_picker = html.split('data-export-station', 1)[1].split('</select>', 1)[0]
    assert '<option value="davis_vue">Davis Vantage Vue</option>' in export_picker
    assert client.get("/api/readings/current?station=ecowitt").json()["reading"]["temperature"] == 90
    assert client.get("/api/readings/current?station=acurite_usb").json()["reading"]["temperature"] == 68
    response = client.post("/api/stations/davis_vue/settings", json={
        "csrf_token": "test-token", "enabled": False, "poll_interval_seconds": 120})
    assert response.status_code == 200 and not settings.davis_enabled
    assert runtime.adapter.read() is None
    assert runtime.data_logger.get_latest()["temperature"] == 64.2
