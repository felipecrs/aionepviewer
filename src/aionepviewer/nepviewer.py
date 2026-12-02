"""Main client for the NEP solar inverter cloud API."""

from __future__ import annotations

import itertools
from datetime import date, datetime, tzinfo
from typing import Any

import aiohttp

from .auth import NepAuth, read_response
from .const import DEFAULT_HOST
from .exceptions import NepApiError, NepAuthError, NepSessionError
from .models.auth import AccountInfo, AuthData
from .models.chart import ChartData, ChartType, DateStatistics, DateStatisticsType
from .models.device import (
    Device,
    DeviceDetail,
    DeviceStatisticsOverview,
    DeviceWifiOta,
    ParameterReading,
    PowerParameter,
)
from .models.module import SiteModulesData
from .models.overview import OverviewData
from .models.playback import PlaybackData, PlaybackType
from .models.product import ProductInfo
from .models.report import ReportSettings
from .models.site import Site, SiteDetail, SiteLayout, SiteOverview, SiteStatusCounts
from .models.weather import Weather


class NepViewer:
    """Async client for the NEP solar inverter cloud API (nepviewer.net).

    Designed to be used as a library for Home Assistant integrations.
    The caller provides an ``aiohttp.ClientSession`` (for connection pooling
    and SSL configuration) and account credentials.

    Parameters
    ----------
    session:
        An ``aiohttp.ClientSession`` instance.  The caller is responsible
        for creating and closing it.
    email:
        NEP account email address.
    password:
        NEP account password.
    host:
        Base URL for the API (default: ``https://api.nepviewer.net``).

    Example
    -------
    ::

        async with aiohttp.ClientSession() as session:
            client = NepViewer(session, "user@example.com", "password")
            auth = await client.authenticate()
            sites = await client.get_sites()
            for site in sites:
                overview = await client.get_site_overview(site.sid)
                print(overview.production.today)

    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        host: str = DEFAULT_HOST,
    ) -> None:
        self._auth = NepAuth(session, email, password, host)

    # ------------------------------------------------------------------
    # Response processing
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        reauthenticate: bool = True,
    ) -> dict[str, Any]:
        """Make an authenticated request and process the response envelope.

        Returns the ``data`` field from the API response envelope.

        The API allows one session per account, so signing in from another
        client invalidates our token.  When a token that was already in use
        is rejected, sign in again and retry the request once. Rejected
        credentials raise :class:`NepAuthError`; a token rejected right after
        signing in raises :class:`NepSessionError`.  With ``reauthenticate``
        false, a rejected token raises :class:`NepAuthError` instead.
        """
        retry = reauthenticate and self._auth.is_token_valid
        while True:
            token = await self._auth.ensure_token()
            resp = await self._auth.request(method, path, json_body=json_body)
            try:
                return await read_response(resp)
            except NepAuthError as err:
                self._auth.clear_token(token)
                if retry:
                    retry = False
                    continue
                if reauthenticate:
                    raise NepSessionError(
                        "The server rejected a token it has just issued"
                    ) from err
                raise

    async def _get_list(
        self,
        path: str,
        key: str,
        filters: dict[str, str],
        page_size: int,
        page_num: int | None,
    ) -> list[dict[str, Any]]:
        """Get one page of a paged list, or every page if page_num is None."""
        items: dict[Any, dict[str, Any]] = {}
        for num in itertools.count() if page_num is None else [page_num]:
            data = await self._request(
                "POST",
                path,
                json_body={
                    "page": {"size": page_size, "num": num},
                    "filters": filters,
                    "sort": [],
                },
            )
            # Stop on a page that adds nothing: past the end it's empty or null,
            # and an API that ignores the page number repeats itself. Items are
            # kept by ID, as one added meanwhile shifts the rest a page later.
            new = {
                item.get(key): item
                for item in data.get("list") or []
                if item.get(key) not in items
            }
            if not new:
                break
            items |= new
            # Without a total, go on until a page adds nothing, as above.
            if (total := data.get("total")) is not None and len(items) >= total:
                break
        return list(items.values())

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    async def authenticate(self) -> AuthData:
        """Sign in and return user/token information.

        This must be called at least once before other API methods.
        Subsequent calls re-authenticate (useful for token refresh).
        """
        return await self._auth.sign_in()

    async def logout(self) -> None:
        """Explicitly log out and invalidate the current session token.

        After calling this, the token is cleared and any subsequent API
        calls will trigger a re-authentication.
        """
        # Signing in again only to log out would end another client's session.
        await self._request("POST", "/account/loginOut", reauthenticate=False)
        self._auth.clear_token()

    async def get_account_info(self) -> AccountInfo:
        """Get detailed profile information for the current user.

        Returns contact details, location, group membership, and OEM info.
        """
        data = await self._request("POST", "/account/info")
        return AccountInfo(data)

    # ------------------------------------------------------------------
    # Global Overview
    # ------------------------------------------------------------------

    async def get_overview(self) -> OverviewData:
        """Get the global overview for all sites (production, benefit, counts)."""
        data = await self._request("POST", "/overview/overview")
        return OverviewData(data)

    async def get_site_status_counts(self) -> SiteStatusCounts:
        """Get the count of sites by online/offline status."""
        data = await self._request("POST", "/overview/siteStatusCounts")
        return SiteStatusCounts(data)

    # ------------------------------------------------------------------
    # Device List
    # ------------------------------------------------------------------

    async def get_devices(
        self,
        *,
        page_size: int = 100,
        page_num: int | None = None,
        keywords: str = "",
        sn: str = "",
        site_name: str = "",
        status: str = "",
    ) -> list[Device]:
        """Get the list of all devices (gateways/microinverters).

        Parameters
        ----------
        page_size:
            Number of results per request.
        page_num:
            Page number, starting at 0. By default, every page is fetched.
        keywords:
            Search keywords filter.
        sn:
            Filter by serial number.
        site_name:
            Filter by site name.
        status:
            Filter by status.

        Returns
        -------
        list[Device]
            The list of devices.
        """
        filters = {
            "keywords": keywords,
            "sn": sn,
            "site_name": site_name,
            "user_email": "",
            "installer_email": "",
            "is_commission": "",
            "model": "null",
            "country_code": "",
            "street": "",
            "status": status,
        }
        items = await self._get_list("/device/list", "sn", filters, page_size, page_num)
        return [Device(d) for d in items]

    # ------------------------------------------------------------------
    # Device Detail & Statistics
    # ------------------------------------------------------------------

    async def get_device_detail(self, sid: str, sn: str) -> DeviceDetail:
        """Get detailed information for a specific device.

        Parameters
        ----------
        sid:
            Site ID.
        sn:
            Device serial number.
        """
        data = await self._request(
            "POST", "/device/detail", json_body={"sid": sid, "sn": sn}
        )
        return DeviceDetail(data)

    async def get_device_statistics_overview(self, sn: str) -> DeviceStatisticsOverview:
        """Get production, benefit, energy flow, and status for a device.

        This is the primary endpoint for device-level sensors in Home Assistant.
        """
        data = await self._request(
            "POST", "/device/statistics/overview", json_body={"sn": sn}
        )
        return DeviceStatisticsOverview(data)

    async def get_device_power_parameters(self, sn: str) -> list[PowerParameter]:
        """Get the list of available power parameters for a device.

        Returns names like "Production", "AC Voltage", "AC Frequency",
        "Temperature", "Power_1", "DC Voltage_1", etc.
        """
        data = await self._request(
            "POST", "/device/powerParamateMap", json_body={"sn": sn}
        )
        return [PowerParameter(p) for p in data.get("list", [])]

    async def get_device_statistics_chart(
        self,
        sn: str,
        chart_type: ChartType,
        *,
        date: str = "",
        range_date: str = "",
        weather_hours: bool = False,
        min_interval: int = 1,
        lines: list[str] | None = None,
    ) -> ChartData:
        """Get chart data for a device.

        Parameters
        ----------
        sn:
            Device serial number.
        chart_type:
            The chart granularity (DAY, DAILY, MONTHLY, YEARLY, INTRADAY_POWER).
        date:
            Date string.  Format depends on chart_type:
            - DAY/INTRADAY_POWER: ``"YYYY-MM-DD"``
            - MONTHLY: ``"YYYY-MM"`` (unused for some types)
        range_date:
            Date range for DAILY type: ``"YYYY-MM-DD~YYYY-MM-DD"``.
        weather_hours:
            Include weather data in the chart.
        min_interval:
            Minimum data interval (for DAY type).
        lines:
            List of parameter names to include (for DAY type, e.g. ``["Production"]``).
        """
        body: dict[str, Any] = {"types": int(chart_type), "sn": sn}
        if date:
            body["date"] = date
        if range_date:
            body["rangeDate"] = range_date
        if chart_type in (ChartType.DAY, ChartType.INTRADAY_POWER):
            body["weatherHours"] = weather_hours
        if chart_type == ChartType.DAY:
            body["minInterval"] = min_interval
            if lines:
                body["lines"] = lines
        data = await self._request("POST", "/device/statistics/echarts", json_body=body)
        return ChartData(data)

    async def get_device_parameter_readings(
        self,
        sn: str,
        parameters: list[PowerParameter],
        day: date,
        time_zone: tzinfo,
    ) -> dict[str, ParameterReading]:
        """Get the last value that a device reported for each parameter on a day.

        Parameters
        ----------
        sn:
            Device serial number.
        parameters:
            The parameters to read, from :meth:`get_device_power_parameters`.
            The units come from them, as the chart has none.
        day:
            The day in the time zone of the site, usually today.
        time_zone:
            The time zone of the site. The chart has the local times of day.

        Returns
        -------
        dict[str, ParameterReading]
            The readings by parameter name. A parameter without a value on
            that day is left out, so the result is empty before the device
            first reports, for example right after midnight.
        """
        if not parameters:
            return {}
        chart = await self.get_device_statistics_chart(
            sn,
            ChartType.DAY,
            date=f"{day:%Y-%m-%d}",
            lines=[parameter.name for parameter in parameters],
        )
        units = {parameter.name: parameter.unit for parameter in parameters}
        readings: dict[str, ParameterReading] = {}
        try:
            for series in chart.series:
                points = [
                    (label, value)
                    for label, value in zip(chart.x_axis_data, series.data, strict=True)
                    if isinstance(value, int | float)
                ]
                if points:
                    label, value = points[-1]
                    readings[series.name] = ParameterReading(
                        value=value,
                        unit=units.get(series.name, ""),
                        time=datetime.combine(
                            day, datetime.strptime(label, "%H:%M").time(), time_zone
                        ),
                    )
        except ValueError as err:
            raise NepApiError(200, f"Unexpected chart: {chart.raw_data!r}") from err
        return readings

    async def get_device_date_statistics(
        self,
        sn: str,
        stat_type: DateStatisticsType,
        date: str,
    ) -> DateStatistics:
        """Get power/consumption/economic statistics for a date period.

        Parameters
        ----------
        sn:
            Device serial number.
        stat_type:
            DAY (date format ``"YYYY-MM-DD"``) or MONTH (``"YYYY-MM"``).
        date:
            The date string matching the stat_type format.
        """
        data = await self._request(
            "POST",
            "/device/statistics/date",
            json_body={"types": int(stat_type), "date": date, "sn": sn},
        )
        return DateStatistics(data)

    async def get_device_playback(
        self,
        sn: str,
        start: str,
        end: str,
        playback_type: PlaybackType = PlaybackType.POWER,
    ) -> PlaybackData:
        """Get 5-minute interval playback data with per-module breakdown.

        Parameters
        ----------
        sn:
            Device serial number.
        start:
            Start date (``"YYYY-MM-DD"``).
        end:
            End date (``"YYYY-MM-DD"``).
        playback_type:
            The type of playback data.
        """
        data = await self._request(
            "POST",
            "/device/playback",
            json_body={
                "sn": sn,
                "types": int(playback_type),
                "start": start,
                "end": end,
            },
        )
        return PlaybackData(data)

    # ------------------------------------------------------------------
    # Site List
    # ------------------------------------------------------------------

    async def get_sites(
        self,
        *,
        page_size: int = 100,
        page_num: int | None = None,
        keywords: str = "",
        site_name: str = "",
    ) -> list[Site]:
        """Get the list of all sites with their device (SN) details.

        Parameters
        ----------
        page_size:
            Number of results per request.
        page_num:
            Page number, starting at 0. By default, every page is fetched.
        keywords:
            Search keywords filter.
        site_name:
            Filter by site name.

        Returns
        -------
        list[Site]
            The list of sites.
        """
        filters = {
            "keywords": keywords,
            "site_name": site_name,
            "user_email": "",
            "installer_email": "",
            "country_code": "",
            "created_start_date": "",
            "created_end_date": "",
            "street": "",
        }
        items = await self._get_list(
            "/site/listWithSN", "sid", filters, page_size, page_num
        )
        return [Site(s) for s in items]

    # ------------------------------------------------------------------
    # Site Detail & Overview
    # ------------------------------------------------------------------

    async def get_site_detail(self, sid: str) -> SiteDetail:
        """Get detailed information for a specific site.

        Parameters
        ----------
        sid:
            Site ID (e.g. ``"BR_20260317_tXFI"``).
        """
        data = await self._request("POST", "/site/detail", json_body={"sid": sid})
        return SiteDetail(data)

    async def get_site_overview(self, sid: str) -> SiteOverview:
        """Get the site overview including production, energy flow, and devices.

        This is the primary endpoint for site-level sensors in Home Assistant.
        """
        data = await self._request("POST", "/site/overview", json_body={"sid": sid})
        return SiteOverview(data)

    async def get_site_modules(
        self, sid: str, page: int | None = None
    ) -> SiteModulesData:
        """Get module-level (per-panel) data for a site.

        This returns individual microinverter module data grouped by device.

        Parameters
        ----------
        sid:
            Site ID.
        page:
            Module page number, starting at 0. By default, every page is
            fetched and the modules of each device are merged.
        """
        if page is not None:
            data = await self._request(
                "POST", "/site/modules", json_body={"sid": sid, "page": page}
            )
            return SiteModulesData(data)

        first = result = await self.get_site_modules(sid, 0)
        if first.is_all:
            return first
        devices: dict[str, dict[str, Any]] = {}
        seen: set[tuple[str, str]] = set()
        for next_page in itertools.count(1):
            before = len(devices) + len(seen)
            for device in result.devices:
                merged = devices.setdefault(
                    device.sn, {**device.raw_data, "modules": []}
                )
                for module in device.modules:
                    if (device.sn, module.plc_sn) not in seen:
                        seen.add((device.sn, module.plc_sn))
                        merged["modules"].append(module.raw_data)
            # Stop on a page that adds nothing: past the end it's empty, and an
            # API that ignores the page number repeats itself.
            if result.is_all or len(devices) + len(seen) == before:
                break
            result = await self.get_site_modules(sid, next_page)
        return SiteModulesData(
            {
                **first.raw_data,
                "list": list(devices.values()),
                "total_plc": len(seen),
                "is_all": True,
            }
        )

    async def get_site_weather(self, sid: str) -> Weather:
        """Get the 7-day weather forecast for a site."""
        data = await self._request("POST", "/site/weather7Day", json_body={"sid": sid})
        return Weather(data)

    async def get_site_statistics_chart(
        self,
        sid: str,
        chart_type: ChartType,
        *,
        date: str = "",
        range_date: str = "",
        weather_hours: bool = False,
    ) -> ChartData:
        """Get chart data for a site.

        Parameters
        ----------
        sid:
            Site ID.
        chart_type:
            The chart granularity (DAY, DAILY, MONTHLY, YEARLY, INTRADAY_POWER).
        date:
            Date string (format depends on chart_type).
        range_date:
            Date range for DAILY type (``"YYYY-MM-DD~YYYY-MM-DD"``).
        weather_hours:
            Include weather data in the chart.
        """
        body: dict[str, Any] = {"types": int(chart_type), "sid": sid}
        if date:
            body["date"] = date
        if range_date:
            body["rangeDate"] = range_date
        if chart_type in (ChartType.DAY, ChartType.INTRADAY_POWER):
            body["weatherHours"] = weather_hours
        data = await self._request("POST", "/site/statistics/echarts", json_body=body)
        return ChartData(data)

    async def get_site_layout(self, sid: str) -> SiteLayout:
        """Get the layout picture and scale for a site.

        Parameters
        ----------
        sid:
            Site ID.
        """
        data = await self._request("POST", "/site/layoutInfo", json_body={"sid": sid})
        return SiteLayout(data)

    # ------------------------------------------------------------------
    # Product Info
    # ------------------------------------------------------------------

    async def get_product_info(self, serial_numbers: list[str]) -> list[ProductInfo]:
        """Get product model and capability info for one or more serial numbers.

        Returns model name, supported functions (parameter settings, network
        config, power switching), and connectivity signals (MQTT, Bluetooth,
        AT command, AP).

        Parameters
        ----------
        serial_numbers:
            List of device serial numbers to look up.
        """
        data = await self._request(
            "POST", "/product/sn/info", json_body={"sn": serial_numbers}
        )
        return [ProductInfo(p) for p in data.get("list", [])]

    # ------------------------------------------------------------------
    # Device WiFi OTA
    # ------------------------------------------------------------------

    async def get_device_wifi_ota(
        self, devices: list[tuple[str, str]]
    ) -> list[DeviceWifiOta]:
        """Check WiFi firmware OTA status for one or more devices.

        Parameters
        ----------
        devices:
            List of ``(sn, wifi_version)`` tuples.  Pass an empty string
            for ``wifi_version`` to just query the current version.

        Returns
        -------
        list[DeviceWifiOta]
            OTA info per device, including current version and update advice.
        """
        payload = [{"sn": sn, "wifiVersion": ver} for sn, ver in devices]
        data = await self._request(
            "POST", "/device/detailWifiOta", json_body={"wifiSn": payload}
        )
        # Response data is a list directly (not wrapped in a "list" key)
        if isinstance(data, list):
            return [DeviceWifiOta(d) for d in data]
        return [DeviceWifiOta(d) for d in data.get("list", [])]

    async def update_device_wifi_version(self, devices: list[tuple[str, str]]) -> None:
        """Report the current WiFi firmware version for devices to the server.

        This is typically called by the Android app after connecting to a
        device to keep the server's firmware records up to date.

        Parameters
        ----------
        devices:
            List of ``(sn, wifi_version)`` tuples.
        """
        payload = [{"sn": sn, "wifiVersion": ver} for sn, ver in devices]
        await self._request(
            "POST", "/device/updateWifiVersion", json_body={"wifiSn": payload}
        )

    # ------------------------------------------------------------------
    # Report Settings
    # ------------------------------------------------------------------

    async def get_report_settings(self, sid: str, sn: str) -> ReportSettings:
        """Get the email report notification settings for a device.

        Parameters
        ----------
        sid:
            Site ID.
        sn:
            Device serial number.
        """
        data = await self._request(
            "POST",
            "/site/sn/report/settings",
            json_body={"sid": sid, "sn": sn},
        )
        return ReportSettings(data)

    async def set_report_settings(
        self,
        sn: str,
        *,
        daily: bool = False,
        weekly: bool = False,
        monthly: bool = False,
        alert_start: str = "8",
        alert_end: str = "17",
    ) -> None:
        """Configure the email report notification settings for a device.

        Parameters
        ----------
        sn:
            Device serial number.
        daily:
            Enable daily production report email.
        weekly:
            Enable weekly production report email.
        monthly:
            Enable monthly production report email.
        alert_start:
            Alert monitoring window start hour (24h format string, e.g. ``"8"``).
        alert_end:
            Alert monitoring window end hour (24h format string, e.g. ``"17"``).
        """
        await self._request(
            "POST",
            "/site/sn/report/setUp",
            json_body={
                "sn": sn,
                "optionsDaily": daily,
                "optionsWeekly": weekly,
                "optionsMonthly": monthly,
                "from": [alert_start, alert_end],
                "alertStart": alert_start,
                "alertEnd": alert_end,
            },
        )
