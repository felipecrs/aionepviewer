"""Tests for the NepViewer client."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from datetime import date, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from aiohttp import ClientSession
from aioresponses import CallbackResult, aioresponses
from yarl import URL

from aionepviewer import NepViewer, ParameterReading, PowerParameter
from aionepviewer.auth import read_response
from aionepviewer.const import API_BASE_PATH, DEFAULT_HOST, REQUEST_TIMEOUT
from aionepviewer.exceptions import (
    NepApiError,
    NepAuthError,
    NepConnectionError,
    NepSessionError,
    NepTimeoutError,
)

from .conftest import (
    ACCOUNT_INFO_RESPONSE,
    DEVICE_LIST_RESPONSE,
    DEVICE_WIFI_OTA_RESPONSE,
    LOGOUT_RESPONSE,
    MODULES_RESPONSE,
    PRODUCT_INFO_RESPONSE,
    REPORT_SETTINGS_RESPONSE,
    REPORT_SETUP_RESPONSE,
    SIGN_IN_RESPONSE,
    SITE_LAYOUT_RESPONSE,
    SITE_LIST_RESPONSE,
    SITE_OVERVIEW_RESPONSE,
)

BASE = f"{DEFAULT_HOST}{API_BASE_PATH}"


def _mock_sign_in(m: aioresponses, token: str = "fake.jwt.token") -> None:
    payload: Any = copy.deepcopy(SIGN_IN_RESPONSE)
    payload["data"]["tokenInfo"]["token"] = token
    m.post(f"{BASE}/sign-in", payload=payload)


def _calls(m: aioresponses, path: str) -> list[Any]:
    return list(m.requests.get(("POST", URL(f"{BASE}{path}")), []))


@pytest.mark.asyncio
async def test_authenticate() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            auth = await client.authenticate()

        assert auth.user_info.email == "test@example.com"
        assert auth.token_info.token == "fake.jwt.token"
        assert auth.site_count == 1


@pytest.mark.asyncio
async def test_get_devices() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", payload=DEVICE_LIST_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            devices = await client.get_devices()

        assert len(devices) == 1
        assert devices[0].sn == "AABB1122"
        assert devices[0].now == 1500
        assert devices[0].is_online is True


@pytest.mark.asyncio
async def test_get_sites() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/listWithSN", payload=SITE_LIST_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            sites = await client.get_sites()

        assert len(sites) == 1
        assert sites[0].sid == "US_TEST_SITE"
        assert sites[0].site_name == "Test Site"
        assert len(sites[0].devices) == 1


LISTS = [
    pytest.param("get_sites", "/site/listWithSN", "sid", id="sites"),
    pytest.param("get_devices", "/device/list", "sn", id="devices"),
]


def _list_page(
    key: str, ids: list[str] | None, total: int | str | None, now: int = 0
) -> dict[str, Any]:
    # A live field, so that an item repeated on another page isn't identical
    items = None if ids is None else [{key: i, "now": now} for i in ids]
    data: dict[str, Any] = {"list": items}
    if total != "missing":
        data["total"] = total
    return {"code": 200, "msg": "Success", "data": data}


@pytest.mark.parametrize(("method", "path", "key"), LISTS)
@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        pytest.param([(["A"], 1)], ["A"], id="one_page"),
        pytest.param(
            [(["A", "B"], 4), (["C", "D"], 4)], ["A", "B", "C", "D"], id="total"
        ),
        pytest.param(
            [(["A"], 3), (["B"], 3), (["C"], 3)], ["A", "B", "C"], id="capped_page"
        ),
        pytest.param(
            [(["A", "B"], 5), (["C"], 5), ([], 5)], ["A", "B", "C"], id="total_too_high"
        ),
        pytest.param([(["A", "B"], 3), (None, 3)], ["A", "B"], id="null_page"),
        pytest.param([(None, 0)], [], id="empty"),
        pytest.param(
            [(["A", "B"], "missing"), (["C"], "missing"), (None, "missing")],
            ["A", "B", "C"],
            id="no_total",
        ),
        pytest.param(
            [(["A", "B"], None), (["C"], None), ([], None)],
            ["A", "B", "C"],
            id="null_total",
        ),
        pytest.param(
            [(["A", "B"], "missing"), (["A", "B"], "missing")],
            ["A", "B"],
            id="no_total_page_ignored",
        ),
        pytest.param([(["A", "B"], 6), (["A", "B"], 6)], ["A", "B"], id="page_ignored"),
        pytest.param(
            [(["A", "B"], 5), (["B", "C"], 5), (["D", "E"], 5)],
            ["A", "B", "C", "D", "E"],
            id="page_shifted",
        ),
    ],
)
async def test_get_list_pages(
    method: str,
    path: str,
    key: str,
    pages: list[tuple[list[str] | None, int | str | None]],
    expected: list[str],
) -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        for num, (ids, total) in enumerate(pages):
            m.post(f"{BASE}{path}", payload=_list_page(key, ids, total, num))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            items = await getattr(client, method)(page_size=2)

        calls = _calls(m, path)

    assert [json.loads(c.kwargs["data"])["page"] for c in calls] == [
        {"size": 2, "num": num} for num in range(len(pages))
    ]
    assert [getattr(item, key) for item in items] == expected


@pytest.mark.parametrize(("method", "path", "key"), LISTS)
async def test_get_list_single_page(method: str, path: str, key: str) -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}{path}", payload=_list_page(key, ["C", "D"], 6))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            items = await getattr(client, method)(page_size=2, page_num=1)

        (call,) = _calls(m, path)

    body = json.loads(call.kwargs["data"])
    assert body["page"] == {"size": 2, "num": 1}
    assert body["sort"] == []
    assert [getattr(item, key) for item in items] == ["C", "D"]


@pytest.mark.asyncio
async def test_get_site_overview() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/overview", payload=SITE_OVERVIEW_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            overview = await client.get_site_overview("US_TEST_SITE")

        assert overview.production.today == 5.5
        assert overview.energy.pv_panel.power == 1500
        assert overview.alert.is_ok is True
        assert overview.is_online is True
        assert len(overview.device_list) == 1


@pytest.mark.asyncio
async def test_get_site_modules() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/modules", payload=MODULES_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            modules_data = await client.get_site_modules("US_TEST_SITE")

        assert modules_data.total_plc == 1
        assert len(modules_data.devices) == 1
        assert modules_data.devices[0].sn == "AABB1122"
        assert len(modules_data.devices[0].modules) == 1
        assert modules_data.devices[0].modules[0].now == 400


def _modules_page(devices: dict[str, list[str]], is_all: bool) -> dict[str, Any]:
    return {
        "code": 200,
        "msg": "Success",
        "data": {
            "list": [
                {"sn": sn, "modules": [{"plcSN": plc_sn} for plc_sn in plc_sns]}
                for sn, plc_sns in devices.items()
            ],
            "total_plc": sum(map(len, devices.values())),
            "is_all": is_all,
        },
    }


@pytest.mark.parametrize(
    ("pages", "requested_pages", "expected"),
    [
        pytest.param(
            [({"A1": ["P1", "P2"]}, True)],
            [0],
            {"A1": ["P1", "P2"]},
            id="one_page",
        ),
        pytest.param(
            [({"A1": ["P1"]}, False), ({"B1": ["P2"]}, False), ({}, False)],
            [0, 1, 2],
            {"A1": ["P1"], "B1": ["P2"]},
            id="ends_with_empty_page",
        ),
        pytest.param(
            [({"a1": ["P1"]}, False), ({"A1": ["P2"], "B1": ["P3"]}, True)],
            [0, 1],
            {"A1": ["P1", "P2"], "B1": ["P3"]},
            id="device_across_pages",
        ),
        pytest.param(
            [({"A1": ["P1"]}, False), ({"A1": ["P2"]}, False), ({"A1": ["P3"]}, True)],
            [0, 1, 2],
            {"A1": ["P1", "P2", "P3"]},
            id="device_across_three_pages",
        ),
        pytest.param(
            [({"A1": ["P1"]}, False), ({"A1": ["P1"]}, False)],
            [0, 1],
            {"A1": ["P1"]},
            id="page_ignored",
        ),
        pytest.param(
            [({"A1": ["P1"]}, False), ({"B1": ["P1"]}, True)],
            [0, 1],
            {"A1": ["P1"], "B1": ["P1"]},
            id="same_module_id_on_two_devices",
        ),
        pytest.param(
            [({"A1": []}, False), ({"B1": ["P1"]}, True)],
            [0, 1],
            {"A1": [], "B1": ["P1"]},
            id="device_without_modules",
        ),
    ],
)
async def test_get_site_modules_pages(
    pages: list[tuple[dict[str, list[str]], bool]],
    requested_pages: list[int],
    expected: dict[str, list[str]],
) -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        for devices, is_all in pages:
            m.post(f"{BASE}/site/modules", payload=_modules_page(devices, is_all))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            modules_data = await client.get_site_modules("US_TEST_SITE")

        calls = _calls(m, "/site/modules")

    assert [json.loads(c.kwargs["data"])["page"] for c in calls] == requested_pages
    assert modules_data.is_all
    assert modules_data.total_plc == sum(map(len, expected.values()))
    assert {
        device.sn: [module.plc_sn for module in device.modules]
        for device in modules_data.devices
    } == expected


async def test_get_site_modules_single_page() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/modules", payload=_modules_page({}, False))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            modules_data = await client.get_site_modules("US_TEST_SITE", page=1)

        (call,) = _calls(m, "/site/modules")

    assert json.loads(call.kwargs["data"]) == {"sid": "US_TEST_SITE", "page": 1}
    assert not modules_data.is_all


PARAMETERS = [
    PowerParameter({"name": "Production", "unit": "W"}),
    PowerParameter({"name": "AC Voltage", "unit": "V"}),
    PowerParameter({"name": "AC Frequency", "unit": "Hz"}),
    PowerParameter({"name": "Temperature", "unit": "°C"}),
]
DAY = date(2026, 12, 2)
SAO_PAULO = ZoneInfo("America/Sao_Paulo")


def _chart(x_axis: list[str], series: dict[str, list[Any]]) -> Any:
    return {
        "code": 200,
        "msg": "Success",
        "data": {
            "legend": list(series),
            "xAxisData": x_axis,
            "series": [
                {"name": name, "unit": "", "stack": "", "data": data}
                for name, data in series.items()
            ],
            "weatherSeries": [],
        },
    }


async def test_get_device_parameter_readings() -> None:
    """The chart has no units, so they come from the parameters."""
    chart = _chart(
        ["05:00", "18:28", "18:33"],
        {
            "Production": [None, None, None],
            "AC Voltage": [243, 236, 240],
            "AC Frequency": [60.1, 60, "-"],
            "Temperature": [21, 29, 28],
        },
    )
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/statistics/echarts", payload=chart)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            readings = await client.get_device_parameter_readings(
                "AABB1122", PARAMETERS, DAY, SAO_PAULO
            )

        (call,) = _calls(m, "/device/statistics/echarts")

    assert json.loads(call.kwargs["data"]) == {
        "types": 1,
        "sn": "AABB1122",
        "date": "2026-12-02",
        "weatherHours": False,
        "minInterval": 1,
        "lines": ["Production", "AC Voltage", "AC Frequency", "Temperature"],
    }
    assert readings == {
        "AC Voltage": ParameterReading(
            value=240, unit="V", time=datetime(2026, 12, 2, 18, 33, tzinfo=SAO_PAULO)
        ),
        "AC Frequency": ParameterReading(
            value=60, unit="Hz", time=datetime(2026, 12, 2, 18, 28, tzinfo=SAO_PAULO)
        ),
        "Temperature": ParameterReading(
            value=28, unit="°C", time=datetime(2026, 12, 2, 18, 33, tzinfo=SAO_PAULO)
        ),
    }


@pytest.mark.parametrize(
    ("x_axis", "data"),
    [(["24:00"], [240]), (["18:28", "18:33"], [240])],
    ids=["bad_time", "missing_time"],
)
async def test_get_device_parameter_readings_unexpected_chart(
    x_axis: list[str], data: list[Any]
) -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(
            f"{BASE}/device/statistics/echarts",
            payload=_chart(x_axis, {"AC Voltage": data}),
        )

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepApiError):
                await client.get_device_parameter_readings(
                    "AABB1122", PARAMETERS, DAY, SAO_PAULO
                )


async def test_get_device_parameter_readings_before_first_report() -> None:
    """Right after midnight, the chart of the day is empty."""
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/statistics/echarts", payload=_chart([], {}))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            readings = await client.get_device_parameter_readings(
                "AABB1122", PARAMETERS, DAY, SAO_PAULO
            )

    assert readings == {}


async def test_get_device_parameter_readings_without_parameters() -> None:
    """Without lines, the chart would have the production instead."""
    with aioresponses() as m:
        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            readings = await client.get_device_parameter_readings(
                "AABB1122", [], DAY, SAO_PAULO
            )

        assert not m.requests

    assert readings == {}


@pytest.mark.parametrize("code", [401, 202, 203, 204, 258])
async def test_auth_error(code: int) -> None:
    """Rejected credentials must not be retried: the backend locks the account."""
    with aioresponses() as m:
        m.post(
            f"{BASE}/sign-in",
            payload={"code": code, "msg": "Invalid credentials", "data": {}},
        )

        async with ClientSession() as session:
            client = NepViewer(session, "bad@example.com", "wrong")
            with pytest.raises(NepAuthError):
                await client.authenticate()


async def test_sign_in_codes_are_api_errors_elsewhere() -> None:
    """Only sign-in treats codes like 204 as rejected credentials."""
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", payload={"code": 204, "msg": "", "data": {}})

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepApiError):
                await client.get_devices()

        assert len(_calls(m, "/sign-in")) == 1


@pytest.mark.asyncio
async def test_api_error() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(
            f"{BASE}/device/list",
            payload={"code": 500, "msg": "Internal Server Error", "data": {}},
        )

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepApiError) as exc_info:
                await client.get_devices()
            assert exc_info.value.code == 500


@pytest.mark.asyncio
async def test_get_product_info() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/product/sn/info", payload=PRODUCT_INFO_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            products = await client.get_product_info(["86D4EC90"])

        assert len(products) == 1
        assert products[0].sn == "86D4EC90"
        assert products[0].model_name == "BDM-2250"
        assert len(products[0].functions) == 3
        assert products[0].functions[0].signal_ap is True


@pytest.mark.asyncio
async def test_get_device_wifi_ota() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/detailWifiOta", payload=DEVICE_WIFI_OTA_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            results = await client.get_device_wifi_ota([("86d33ec0", "")])

        assert len(results) == 1
        assert results[0].sn == "86D33EC0"
        assert results[0].wifi_version == "3.01.25"
        assert results[0].update_available is False


@pytest.mark.asyncio
async def test_get_site_layout() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/layoutInfo", payload=SITE_LAYOUT_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            layout = await client.get_site_layout("BR_20260317_tXFI")

        assert layout.sid == "BR_20260317_tXFI"
        assert layout.site_name == "Test Site"


@pytest.mark.asyncio
async def test_get_account_info() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/account/info", payload=ACCOUNT_INFO_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            info = await client.get_account_info()

        assert info.uid == "20260317190316_sQux"
        assert info.email == "test@example.com"
        assert info.country_code == "BR"
        assert info.contact_person == "Test User"
        assert info.group_name == "End User - Layout"


@pytest.mark.asyncio
async def test_logout() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/account/loginOut", payload=LOGOUT_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.authenticate()
            assert client._auth.token is not None
            await client.logout()
            assert client._auth.token is None


@pytest.mark.asyncio
async def test_get_report_settings() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/sn/report/settings", payload=REPORT_SETTINGS_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            settings = await client.get_report_settings("BR_TEST", "86D4EC90")

        assert settings.sn == "86D4EC90"
        assert settings.daily is True
        assert settings.weekly is False
        assert settings.monthly is True
        assert settings.alert_start == "8"
        assert settings.alert_end == "17"


@pytest.mark.asyncio
async def test_set_report_settings() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/site/sn/report/setUp", payload=REPORT_SETUP_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            # Should not raise
            await client.set_report_settings(
                "86D4EC90",
                daily=True,
                weekly=True,
                monthly=True,
                alert_start="9",
                alert_end="18",
            )


@pytest.mark.asyncio
async def test_http_401_raises_session_error() -> None:
    """HTTP-level 401 for a token just issued raises NepSessionError."""
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", status=401, body="")

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepSessionError):
                await client.get_devices()
            assert client._auth.token is None

        # The token was issued for this request, so signing in again is futile.
        assert len(_calls(m, "/sign-in")) == 1


@pytest.mark.parametrize(
    "rejection",
    [
        {"status": 401, "body": ""},
        {"payload": {"code": 401, "msg": "Token expired", "data": {}}},
        {"payload": {"code": 223, "msg": "Please log out and log in again"}},
    ],
    ids=["http-status", "api-code", "signed-in-elsewhere"],
)
async def test_invalidated_session_signs_in_again(rejection: dict[str, Any]) -> None:
    """A token that is rejected after working is replaced, and the request retried."""
    with aioresponses() as m:
        _mock_sign_in(m, "first.token")
        _mock_sign_in(m, "second.token")
        m.post(f"{BASE}/device/list", **rejection)
        m.post(f"{BASE}/device/list", payload=DEVICE_LIST_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.authenticate()
            devices = await client.get_devices()

        assert devices[0].sn == "AABB1122"
        assert client._auth.token == "second.token"
        assert len(_calls(m, "/sign-in")) == 2
        tokens = [
            c.kwargs["headers"]["authorization"] for c in _calls(m, "/device/list")
        ]
        assert tokens == ["first.token", "second.token"]


async def test_rejected_again_after_signing_in_raises() -> None:
    with aioresponses() as m:
        _mock_sign_in(m, "first.token")
        _mock_sign_in(m, "second.token")
        m.post(f"{BASE}/device/list", status=401, body="", repeat=True)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.authenticate()
            with pytest.raises(NepSessionError) as exc_info:
                await client.get_devices()
            assert client._auth.token is None

        # Callers stop retrying on NepAuthError, which this must not trigger.
        assert not isinstance(exc_info.value, NepAuthError)
        assert len(_calls(m, "/sign-in")) == 2
        assert len(_calls(m, "/device/list")) == 2


async def test_rejected_credentials_on_retry_raise_auth_error() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(
            f"{BASE}/sign-in",
            payload={"code": 202, "msg": "Invalid credentials", "data": {}},
        )
        m.post(f"{BASE}/device/list", status=401, body="")

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.authenticate()
            with pytest.raises(NepAuthError):
                await client.get_devices()

        assert len(_calls(m, "/sign-in")) == 2


async def test_logout_with_invalidated_session_does_not_sign_in_again() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/account/loginOut", status=401, body="")

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.authenticate()
            with pytest.raises(NepAuthError):
                await client.logout()
            assert client._auth.token is None

        assert len(_calls(m, "/sign-in")) == 1


async def test_concurrent_requests_share_one_sign_in() -> None:
    """Parallel sign-ins would invalidate each other's tokens."""

    async def slow_sign_in(url: URL, **kwargs: Any) -> CallbackResult:
        await asyncio.sleep(0.01)  # Let the other requests start meanwhile.
        return CallbackResult(payload=SIGN_IN_RESPONSE)

    with aioresponses() as m:
        m.post(f"{BASE}/sign-in", callback=slow_sign_in, repeat=True)
        m.post(f"{BASE}/device/list", payload=DEVICE_LIST_RESPONSE, repeat=True)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            results = await asyncio.gather(*(client.get_devices() for _ in range(3)))

        assert all(devices[0].sn == "AABB1122" for devices in results)
        assert len(_calls(m, "/sign-in")) == 1


async def test_requests_have_a_timeout() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", payload=DEVICE_LIST_RESPONSE)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            await client.get_devices()

        for path in ("/sign-in", "/device/list"):
            assert _calls(m, path)[0].kwargs["timeout"].total == REQUEST_TIMEOUT


async def test_request_timeout_raises_timeout_error() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", exception=aiohttp.ServerTimeoutError("slow"))

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepTimeoutError):
                await client.get_devices()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (aiohttp.ClientPayloadError("truncated"), NepConnectionError),
        (TimeoutError(), NepTimeoutError),
    ],
)
async def test_errors_while_reading_body_are_wrapped(
    error: Exception, expected: type[Exception]
) -> None:
    resp = Mock(status=200, read=AsyncMock(side_effect=error))
    with pytest.raises(expected):
        await read_response(resp)


@pytest.mark.parametrize("body", ["", "<html>Bad Gateway</html>", "[]"])
async def test_malformed_body_raises_api_error(body: str) -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", body=body)

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepApiError):
                await client.get_devices()


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_server_error_raises_connection_error(status: int) -> None:
    """A failing server is unreachable for the caller, not an API error."""
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", status=status, body="<html>Bad Gateway</html>")

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            with pytest.raises(NepConnectionError, match=f"HTTP {status}"):
                await client.get_devices()


async def test_null_data_is_treated_as_empty() -> None:
    with aioresponses() as m:
        _mock_sign_in(m)
        m.post(f"{BASE}/device/list", payload={"code": 200, "msg": "", "data": None})

        async with ClientSession() as session:
            client = NepViewer(session, "test@example.com", "password")
            assert await client.get_devices() == []


def test_sign_header_computed() -> None:
    """Verify that the sign header is MD5(body).upper()."""
    from aionepviewer.auth import NepAuth

    # Empty body → well-known MD5 of empty string
    assert NepAuth._compute_sign(b"") == "D41D8CD98F00B204E9800998ECF8427E"

    # Known body
    body = b'{"sid":"BR_20260317_tXFI"}'
    expected = hashlib.md5(body).hexdigest().upper()
    assert NepAuth._compute_sign(body) == expected

    # Compact JSON (no spaces)
    body2 = json.dumps({"sid": "TEST"}, separators=(",", ":")).encode()
    expected2 = hashlib.md5(body2).hexdigest().upper()
    assert NepAuth._compute_sign(body2) == expected2
