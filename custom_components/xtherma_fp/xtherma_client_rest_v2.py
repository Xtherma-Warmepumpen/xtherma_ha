"""Client to access Fernportal REST API v2."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.helpers.entity import EntityDescription

from .const import (
    FERNPORTAL_RATE_LIMIT_S,
    FERNPORTAL_TIMEOUT_S,
    KEY_AVAILABILITY,
    KEY_CURSOR,
    KEY_ENTRY_KEY,
    KEY_ENTRY_VALUE,
    KEY_ERROR,
    KEY_ERROR_CODE,
    KEY_ITEMS,
    KEY_NEXT_CURSOR,
    KEY_OBSERVED_AT,
    KEY_PENDING,
    KEY_UNIT,
    KEY_UNKNOWN_KEYS,
)
from .entity_descriptors import ENTITY_DESCRIPTIONS
from .xtherma_client_common import (
    XthermaClient,
    XthermaError,
    XthermaReadOnlyError,
    XthermaRestApiError,
    XthermaRestAuthError,
    XthermaRestBlockedError,
    XthermaRestDurableForbiddenError,
    XthermaRestMalformedError,
    XthermaRestRateLimitedError,
    XthermaRestScopeError,
    XthermaTimeoutError,
)

_LOGGER = logging.getLogger(__name__)

# dispatch is on the closed-enum CODES each exception class owns;
# unknown codes fall back on the HTTP status.
# `missing_credentials` is deliberately in no set: it signals a client bug
# and must never reach the auth class.
_CODE_LOCKED_OUT = "locked_out"  # the failed-attempt flavor of the 429 pair

_HTTP_BAD_REQUEST = 400
_HTTP_TOO_MANY_REQUESTS = 429


class XthermaClientRestV2(XthermaClient):
    """REST API v2 access client (read-only, per-device (key, serial)-pure).

    Values arrive in display units: the parser never applies factors —
    double scaling is the main hazard of this transport.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        serial_number: str,
        session: aiohttp.ClientSession,
    ) -> None:
        """Class constructor."""
        self._base_url = base_url
        self._api_key = api_key
        self._serial_number = serial_number
        self._session = session
        self._unavailable_reasons: dict[str, str] = {}

    def unavailable_reasons(self) -> dict[str, str]:
        """Return the last poll's device-declared-unavailable key/reason map."""
        return self._unavailable_reasons

    def update_interval(self) -> timedelta:
        """Return update interval for data coordinator (fixed 61 s)."""
        return timedelta(seconds=FERNPORTAL_RATE_LIMIT_S)

    async def connect(self) -> None:
        """Not required for REST."""

    async def disconnect(self) -> None:
        """Not required for REST."""

    async def async_get_data(self) -> dict[str, int | float]:
        """Obtain fresh data from GET /devices/{sn}/values."""
        body = await self._async_get(f"/devices/{self._serial_number}/values")
        return self._parse_values(body)

    async def async_get_account(self) -> dict[str, Any]:
        """Return the GET /me capability probe (used by the config flow)."""
        return await self._async_get("/me")

    async def async_list_devices(self) -> list[dict[str, Any]]:
        """Return the full GET /devices list, cursor-followed.

        Never shortcuts to the first item; follows ``next_cursor`` until the
        last page (``next_cursor: null``).
        """
        devices: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            body = await self._async_get(
                "/devices", params={KEY_CURSOR: cursor} if cursor else None
            )
            items = body.get(KEY_ITEMS)
            if not isinstance(items, list):
                _LOGGER.error("REST API v2 devices response malformed")
                raise XthermaRestMalformedError
            devices.extend(item for item in items if isinstance(item, dict))
            cursor = body.get(KEY_NEXT_CURSOR)
            if cursor is None:
                return devices

    async def async_get_device(self, serial_number: str) -> dict[str, Any]:
        """Return GET /devices/{sn} (reconfigure probe)."""
        return await self._async_get(f"/devices/{serial_number}")

    async def _async_get(self, path: str, params: dict[str, str] | None = None) -> Any:  # noqa: ANN401 - raw portal JSON, validated per endpoint
        """GET one endpoint with bearer auth and code-based error mapping."""
        headers = {"Authorization": f"Bearer {self._api_key}"}
        timeout = aiohttp.ClientTimeout(total=FERNPORTAL_TIMEOUT_S)
        status = 0
        response_headers: Mapping[str, str] = {}
        json_data: Any = None
        try:
            async with self._session.get(
                f"{self._base_url}{path}",
                timeout=timeout,
                headers=headers,
                params=params or None,
            ) as response:
                status = response.status
                # keep the case-insensitive CIMultiDict: dict() would make
                # Retry-After/X-RateLimit-* lookups case-sensitive and
                # silently drop them on HTTP/2 (all-lowercase wire names)
                response_headers = response.headers
                self._log_quota(response_headers)
                try:
                    json_data = await response.json(content_type=None)
                except (aiohttp.ClientError, ValueError):
                    if status < _HTTP_BAD_REQUEST:
                        raise
                    # a non-JSON error body still maps on the status
                    json_data = None
        except asyncio.exceptions.TimeoutError as err:
            _LOGGER.debug("API v2 request timed out")
            raise XthermaTimeoutError from err
        except XthermaError:
            raise
        except Exception as err:
            _LOGGER.debug("Unknown API v2 error %s", err)
            raise XthermaError from err
        if status >= _HTTP_BAD_REQUEST:
            raise self._map_error(status, response_headers, json_data)
        return json_data

    @staticmethod
    def _log_quota(headers: Mapping[str, str]) -> None:
        """Debug-log the quota headers (log-only, no action)."""
        if "X-RateLimit-Limit" in headers:
            _LOGGER.debug(
                "API v2 quota: limit=%s remaining=%s reset=%s",
                headers.get("X-RateLimit-Limit"),
                headers.get("X-RateLimit-Remaining"),
                headers.get("X-RateLimit-Reset"),
            )

    def _map_error(
        self,
        status: int,
        headers: Mapping[str, str],
        body: Any,  # noqa: ANN401
    ) -> XthermaError:
        """Translate an error response into the v2 exception taxonomy.

        Dispatch is on ``error.code`` only — the German ``message`` is not
        part of the contract; unknown codes fall back on the HTTP status.
        """
        code: str | None = None
        if isinstance(body, dict) and isinstance(body.get(KEY_ERROR), dict):
            raw_code = body[KEY_ERROR].get(KEY_ERROR_CODE)
            if isinstance(raw_code, str):
                code = raw_code
        _LOGGER.debug("API v2 error status=%s code=%s", status, code)
        if status == _HTTP_TOO_MANY_REQUESTS:
            # fixed check order: a 429 is never a credential problem
            return XthermaRestRateLimitedError(
                retry_after_s=self._parse_retry_after(headers),
                locked_out=code == _CODE_LOCKED_OUT,
            )
        if code in XthermaRestAuthError.CODES:
            return XthermaRestAuthError(code)
        if code in XthermaRestBlockedError.CODES:
            return XthermaRestBlockedError(code)
        if code in XthermaRestDurableForbiddenError.CODES:
            return XthermaRestDurableForbiddenError(code)
        if code in XthermaRestScopeError.CODES:
            return XthermaRestScopeError()
        return XthermaRestApiError(status)

    @staticmethod
    def _parse_retry_after(headers: Mapping[str, str]) -> int | None:
        """Extract the ``Retry-After`` seconds, None when unusable."""
        raw = headers.get("Retry-After")
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            _LOGGER.debug("Ignoring unparsable Retry-After header %r", raw)
            return None

    def _parse_values(self, body: Any) -> dict[str, int | float]:  # noqa: ANN401
        """Convert the /values items into the normalized key/value mapping.

        Values are display-unit JSON numbers already: never ``apply_factor``,
        never ``int()`` truncation, never ``bool`` coercion. Per-entry skips
        (valueless / null / non-numeric) never abort the poll.

        ``availability`` qualifies every entry: ``value`` is ``null`` exactly
        when it is anything other than ``available``. The reason enum is open
        — the spec extends it additively, so any value is treated alike and
        logged raw. A missing ``availability`` field on the wire tolerates
        the pre-change contract and means available; ``value`` is then still
        null-guarded (entries without a readable value are skipped, never 0).
        Valueless duplicates of a served ``key`` never clobber the value:
        they are skipped before the value is read.
        """
        if not isinstance(body, dict) or not isinstance(body.get(KEY_ITEMS), list):
            _LOGGER.error("REST API v2 response malformed")
            raise XthermaRestMalformedError
        if body.get(KEY_UNKNOWN_KEYS):
            _LOGGER.debug("API v2 unknown_keys: %s", body[KEY_UNKNOWN_KEYS])
        result: dict[str, int | float] = {}
        unavailable: dict[str, str] = {}
        for item in body[KEY_ITEMS]:
            if not isinstance(item, dict):
                _LOGGER.warning("Skipping non-object item %s", item)
                continue
            if (key := item.get(KEY_ENTRY_KEY)) is None:
                continue
            availability = item.get(KEY_AVAILABILITY)
            if availability is not None and availability != "available":
                # device does not serve this entry right now: expected,
                # debug-only — the open enum names why (unknown values are
                # handled alike per the spec's forward-compat rule). The
                # reason is kept per key so the coordinator can tell these
                # apart from genuinely absent keys; a non-string
                # availability is a contract violation, never a reason.
                if isinstance(availability, str):
                    unavailable[key] = availability
                    _LOGGER.debug(
                        'Skipping unavailable entry key="%s" availability="%s"',
                        key,
                        availability,
                    )
                else:
                    _LOGGER.warning(
                        'Skipping entry with unusable availability key="%s" '
                        'availability="%s"',
                        key,
                        availability,
                    )
                continue
            raw_value = item.get(KEY_ENTRY_VALUE)
            if raw_value is None:
                # no value (pre-change shape without availability field, or
                # contract violation): entity goes unavailable, never 0
                _LOGGER.debug('Skipping entry without value key="%s"', key)
                continue
            if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
                # guards the full 8-type vocabulary (enum/switch values are
                # numeric; string/datetime/bits/timer are not)
                _LOGGER.warning(
                    'Skipping entry with non-numeric value key="%s" value="%s"',
                    key,
                    raw_value,
                )
                continue
            result[key] = raw_value
            _LOGGER.debug(
                'key="%s" value="%s" unit="%s" pending="%s" observed_at="%s"',
                key,
                raw_value,
                item.get(KEY_UNIT),
                item.get(KEY_PENDING),
                item.get(KEY_OBSERVED_AT),
            )
        # swap only on a fully parsed payload: a raising poll keeps the
        # previous poll's map, mirroring the coordinator's stale-data policy
        self._unavailable_reasons = unavailable
        return result

    async def async_put_data(self, value: int | float, desc: EntityDescription) -> None:
        """Write data."""
        del value
        del desc
        _LOGGER.debug("Cannot write values using REST API connection")
        raise XthermaReadOnlyError

    def write_windows(
        self, desc: EntityDescription
    ) -> tuple[timedelta, timedelta] | None:
        """No write windows: the REST transport is read-only."""
        del desc
        return None

    def get_entity_descriptions(self) -> list[EntityDescription]:
        """Get all entity descriptions."""
        return ENTITY_DESCRIPTIONS
