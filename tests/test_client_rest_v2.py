"""Tests for the Fernportal REST API v2 client."""

import asyncio
import logging
from typing import Any

import pytest
from homeassistant.helpers import aiohttp_client
from pytest_homeassistant_custom_component.common import (
    load_json_value_fixture,
)

from custom_components.xtherma_fp.const import FERNPORTAL_URL, FERNPORTAL_URL_V2
from custom_components.xtherma_fp.xtherma_client_common import (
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
from custom_components.xtherma_fp.xtherma_client_rest import XthermaClientRest
from custom_components.xtherma_fp.xtherma_client_rest_v2 import XthermaClientRestV2
from tests.const import MOCK_API_KEY, MOCK_SERIAL_NUMBER

_VALUES_URL = f"{FERNPORTAL_URL_V2}/devices/{MOCK_SERIAL_NUMBER}/values"

_V2_VALUES = load_json_value_fixture("rest_v2_response.json")
_V1_RESPONSE = load_json_value_fixture("rest_response.json")

# Keys the v2 capture serves without a value: value is null, or
# availability is present but != "available" (open enum, e.g. missing,
# no_data). Derived from the fixture rather than hand-listed, so a
# re-recording that adds or drops unserved keys needs no test edits; the
# availability term also pins contract violations (flagged valueless,
# value non-null).
_V2_UNSERVED_KEYS = {
    item["key"]
    for item in _V2_VALUES["items"]
    if item.get("value") is None
    or ((av := item.get("availability")) is not None and av != "available")
}


def _client(hass) -> XthermaClientRestV2:
    return XthermaClientRestV2(
        base_url=FERNPORTAL_URL_V2,
        api_key=MOCK_API_KEY,
        serial_number=MOCK_SERIAL_NUMBER,
        session=aiohttp_client.async_get_clientsession(hass),
    )


def _items(*items: dict[str, Any]) -> dict[str, Any]:
    """Wrap items into a valid /values body."""
    return {"items": list(items), "unknown_keys": []}


def _error_body(code: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": "Deutsch, nicht Teil des Vertrags"}}


# parsing


async def test_values_parses_fixture(hass, aioclient_mock):
    """Dual fixture parses to display-unit values, sentinel entries skipped."""
    aioclient_mock.get(_VALUES_URL, json=_V2_VALUES)
    data = await _client(hass).async_get_data()
    assert data["tvl"] == 26.1  # raw 261 x /10 — native JSON float
    assert data["310"] == 1
    # in_total 0.0 at idle is a real reading (the v1 fixture's null was a
    # portal bug), so it must pass through unscaled
    assert data["in_total"] == 0.0
    # guards: null entries never enter the mapping (never 0)
    for skipped in ("sentinel_null", "sentinel_string", "sentinel_bool"):
        assert skipped not in data


async def test_parity_with_v1_fixture(hass, aioclient_mock):
    """v1 post-factor output == v2 output on every shared quantity.

    Structural pin against the double-scaling hazard. The fixtures are live
    1:1 recordings, never hand-forced into agreement, so the portal-side
    quantity drift is pinned explicitly instead of silently tolerated — a
    NEW drift key fails the set assertions below and forces a conscious
    update. Entries the v2 capture serves without a value (availability
    says why) are exempt via `_V2_UNSERVED_KEYS`, derived from the
    fixture itself.
    """
    aioclient_mock.get(f"{FERNPORTAL_URL}/{MOCK_SERIAL_NUMBER}", json=_V1_RESPONSE)
    aioclient_mock.get(_VALUES_URL, json=_V2_VALUES)
    v1 = XthermaClientRest(
        url=FERNPORTAL_URL,
        api_key=MOCK_API_KEY,
        serial_number=MOCK_SERIAL_NUMBER,
        session=aiohttp_client.async_get_clientsession(hass),
    )
    left = await v1.async_get_data()
    right = await _client(hass).async_get_data()
    assert set(left) - set(right) == _V2_UNSERVED_KEYS & set(left)
    assert set(right) - set(left) == {"in_total"}
    shared = set(left) & set(right)
    assert len(shared) >= 88
    for key in shared:
        assert left[key] == right[key], key


async def test_no_factor_applied(hass, aioclient_mock):
    """The v2 path never applies binding factors."""
    # tvl has factor /10; the payload value must pass through unscaled
    aioclient_mock.get(_VALUES_URL, json=_items({"key": "tvl", "value": 26.1}))
    data = await _client(hass).async_get_data()
    assert data == {"tvl": 26.1}


async def test_null_value_skipped_not_zero(hass, aioclient_mock):
    """A null value means no data, never 0."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"key": "tvl", "value": None}, {"key": "trl", "value": 26.7}),
    )
    data = await _client(hass).async_get_data()
    assert data == {"trl": 26.7}


@pytest.mark.parametrize("bad_value", ["-9.5", "on", [1, 2], {"a": 1}, True, False])
async def test_non_numeric_value_skipped_per_entry(hass, aioclient_mock, bad_value):
    """Non-numeric values (8-type vocabulary) are skipped, poll survives.

    True/False pin that bool is never coerced to int.
    """
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"key": "tvl", "value": bad_value}, {"key": "310", "value": 1}),
    )
    data = await _client(hass).async_get_data()
    assert data == {"310": 1}


async def test_null_observed_at_is_log_only(hass, aioclient_mock, caplog):
    """observed_at null is log-only, never an availability gate."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "tvl", "value": 4.2, "pending": False, "observed_at": None}
        ),
    )
    with caplog.at_level(
        logging.DEBUG, logger="custom_components.xtherma_fp.xtherma_client_rest_v2"
    ):
        data = await _client(hass).async_get_data()
    assert data == {"tvl": 4.2}  # rendered despite missing observation stamp
    assert 'key="tvl"' in caplog.text
    assert "observed_at=" in caplog.text


async def test_entry_without_key_skipped(hass, aioclient_mock):
    """An item without key is ignored, not fatal."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"value": 1}, {"key": "310", "value": 1}),
    )
    data = await _client(hass).async_get_data()
    assert data == {"310": 1}


def _caplog_client(caplog):
    """Enter DEBUG on the v2 client logger."""
    return caplog.at_level(
        logging.DEBUG, logger="custom_components.xtherma_fp.xtherma_client_rest_v2"
    )


async def test_unavailable_entry_skipped_as_debug(hass, aioclient_mock, caplog):
    """An entry with availability != available is expected: debug-only skip."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {
                "key": "817",
                "value": None,
                "unit": "K",
                "availability": "version",
                "pending": False,
                "observed_at": None,
            },
            {"key": "310", "value": 1, "availability": "available"},
        ),
    )
    with _caplog_client(caplog):
        data = await _client(hass).async_get_data()
    assert data == {"310": 1}
    assert 'Skipping unavailable entry key="817" availability="version"' in caplog.text
    assert "WARNING" not in caplog.text


@pytest.mark.parametrize(
    "availability",
    ["unknown", "hardware", "version", "inactive", "missing", "no_data"],
)
async def test_unavailable_reasons_all_skipped(hass, aioclient_mock, availability):
    """Every enum availability value other than available is skipped alike.

    The spec extends this enum additively (missing = sensor not attached,
    no_data = device has not reported yet); unknown future values fall
    through to the same skip.
    """
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "816", "value": None, "availability": availability},
            {"key": "310", "value": 1},
        ),
    )
    data = await _client(hass).async_get_data()
    assert data == {"310": 1}


async def test_unknown_availability_still_skipped(hass, aioclient_mock, caplog):
    """A value outside the known enum is treated as valueless, logged raw."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "816", "value": None, "availability": "kuenftiger_grund"},
            {"key": "310", "value": 1},
        ),
    )
    with _caplog_client(caplog):
        data = await _client(hass).async_get_data()
    assert data == {"310": 1}
    assert 'availability="kuenftiger_grund"' in caplog.text


async def test_no_data_availability_skipped_quietly(hass, aioclient_mock, caplog):
    """no_data qualifies a null value like any other reason: debug-only.

    The pre-change "supported but no value" state is closed by the
    availability contract — every null value now carries a reason; the
    transient no-data case is just another enum value, never a warning.
    """
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "trl", "value": None, "availability": "no_data"},
            {"key": "310", "value": 1},
        ),
    )
    with _caplog_client(caplog):
        data = await _client(hass).async_get_data()
    assert data == {"310": 1}
    assert 'Skipping unavailable entry key="trl" availability="no_data"' in caplog.text
    assert "WARNING" not in caplog.text


async def test_missing_availability_field_parses_unchanged(hass, aioclient_mock):
    """Pre-change wire shape (no availability field) parses identically."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "tvl", "value": 26.1, "unit": "°C", "pending": False},
            {"key": "310", "value": 1},
        ),
    )
    data = await _client(hass).async_get_data()
    assert data == {"tvl": 26.1, "310": 1}


@pytest.mark.parametrize("unavailable_first", [False, True])
async def test_duplicate_key_unavailable_never_clobbers(
    hass, aioclient_mock, unavailable_first
):
    """Same key served + valueless (both orderings): value survives.

    One key can carry one entry per controller software level;
    availability tells which applies. The valueless twin must never drop
    the value.
    """
    served = {"key": "501", "value": 50, "availability": "available"}
    unavailable = {"key": "501", "value": None, "availability": "version"}
    items = [unavailable, served] if unavailable_first else [served, unavailable]
    aioclient_mock.get(_VALUES_URL, json=_items(*items))
    data = await _client(hass).async_get_data()
    assert data == {"501": 50}


@pytest.mark.parametrize("bad_availability", [1, 0, True, [True], {"x": 1}])
async def test_non_string_availability_defended(hass, aioclient_mock, bad_availability):
    """A non-string availability skips the entry, poll survives."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "tvl", "value": 26.1, "availability": bad_availability},
            {"key": "310", "value": 1},
        ),
    )
    client = _client(hass)
    data = await client.async_get_data()
    assert data == {"310": 1}
    # a contract violation never becomes a reason: reads must still warn
    assert client.unavailable_reasons() == {}


async def test_unavailable_reasons_map_exposed(hass, aioclient_mock):
    """Device-declared-unavailable entries surface as key -> reason."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_items(
            {"key": "tk2", "value": None, "availability": "missing"},
            {"key": "ld2", "value": None, "availability": "hardware"},
            {"key": "tvl", "value": 26.1, "availability": "available"},
        ),
    )
    client = _client(hass)
    data = await client.async_get_data()
    assert data == {"tvl": 26.1}
    assert client.unavailable_reasons() == {"tk2": "missing", "ld2": "hardware"}


async def test_unavailable_reasons_rebuilt_each_poll(hass, aioclient_mock):
    """The map reflects only the latest poll: a recovered key leaves it."""
    client = _client(hass)
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"key": "tk2", "value": None, "availability": "missing"}),
    )
    await client.async_get_data()
    assert client.unavailable_reasons() == {"tk2": "missing"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"key": "tk2", "value": 21.5, "availability": "available"}),
    )
    await client.async_get_data()
    assert client.unavailable_reasons() == {}


async def test_unavailable_reasons_need_a_reason(hass, aioclient_mock):
    """Valueless without availability (pre-change shape) carries no reason."""
    aioclient_mock.get(_VALUES_URL, json=_items({"key": "trl", "value": None}))
    client = _client(hass)
    await client.async_get_data()
    assert client.unavailable_reasons() == {}


async def test_unavailable_reasons_survive_failed_poll(hass, aioclient_mock):
    """A raising poll keeps the previous map, mirroring stale-data policy."""
    client = _client(hass)
    aioclient_mock.get(
        _VALUES_URL,
        json=_items({"key": "tk2", "value": None, "availability": "missing"}),
    )
    await client.async_get_data()
    aioclient_mock.clear_requests()
    aioclient_mock.get(_VALUES_URL, json={})
    with pytest.raises(XthermaRestMalformedError):
        await client.async_get_data()
    assert client.unavailable_reasons() == {"tk2": "missing"}


async def test_v1_transport_reports_no_unavailable_reasons(hass):
    """Base default: transports without availability qualify nothing."""
    v1 = XthermaClientRest(
        url=FERNPORTAL_URL,
        api_key=MOCK_API_KEY,
        serial_number=MOCK_SERIAL_NUMBER,
        session=aiohttp_client.async_get_clientsession(hass),
    )
    assert v1.unavailable_reasons() == {}


@pytest.mark.parametrize(
    "payload",
    [
        {},  # missing items
        {"items": "not-a-list", "unknown_keys": []},
        {"items": None},
        [],  # not an object
    ],
)
async def test_malformed_payload_raises(hass, aioclient_mock, payload):
    """Response shape validation mirrors v1: malformed fails the update."""
    aioclient_mock.get(_VALUES_URL, json=payload)
    with pytest.raises(XthermaRestMalformedError, match="malformed REST API response"):
        await _client(hass).async_get_data()


# error taxonomy


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        # permanent credential codes -> auth
        (401, "invalid_credentials", XthermaRestAuthError),
        (401, "credential_expired", XthermaRestAuthError),
        (401, "credential_revoked", XthermaRestAuthError),
        # client bug -> never auth, falls back on the status
        (401, "missing_credentials", XthermaRestApiError),
        # device blocks
        (403, "consent_blocked", XthermaRestBlockedError),
        (403, "privacy_mode_blocked", XthermaRestBlockedError),
        # durable 403 repair-issue class
        (403, "twofa_required", XthermaRestDurableForbiddenError),
        (403, "ip_not_allowed", XthermaRestDurableForbiddenError),
        (403, "api_access_disabled", XthermaRestDurableForbiddenError),
        # scope: own class, no reauth, no issue
        (403, "insufficient_scope", XthermaRestScopeError),
        # remaining closed-enum codes -> HTTP status fallback
        (400, "validation_error", XthermaRestApiError),
        (403, "login_required", XthermaRestApiError),
        (404, "device_not_found", XthermaRestApiError),
        (404, "not_found", XthermaRestApiError),
        (405, "method_not_allowed", XthermaRestApiError),
        (429, "rate_limited", XthermaRestRateLimitedError),
        (429, "locked_out", XthermaRestRateLimitedError),
        (500, "internal_error", XthermaRestApiError),
    ],
)
async def test_error_code_dispatch(hass, aioclient_mock, status, code, expected):
    """All 18 closed-enum codes map to the expected exception class."""
    aioclient_mock.get(_VALUES_URL, json=_error_body(code), status=status)
    with pytest.raises(expected) as exc_info:
        await _client(hass).async_get_data()
    if expected is XthermaRestApiError:
        assert exc_info.value.code == status
    if expected is XthermaRestAuthError:
        assert exc_info.value.code == code
    if expected is XthermaRestRateLimitedError:
        assert exc_info.value.locked_out == (code == "locked_out")


async def test_unknown_code_falls_back_on_status(hass, aioclient_mock):
    """Unknown codes are handled by HTTP status (forward-compat)."""
    aioclient_mock.get(
        _VALUES_URL, json=_error_body("code_from_the_future"), status=418
    )
    with pytest.raises(XthermaRestApiError) as exc_info:
        await _client(hass).async_get_data()
    assert exc_info.value.code == 418


async def test_error_body_missing_falls_back_on_status(hass, aioclient_mock):
    """A status error without usable error body still maps on status."""
    aioclient_mock.get(_VALUES_URL, text="Gateway timed out", status=502)
    with pytest.raises(XthermaRestApiError) as exc_info:
        await _client(hass).async_get_data()
    assert exc_info.value.code == 502


async def test_retry_after_extracted(hass, aioclient_mock):
    """Retry-After seconds reach the rate-limit exception."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_error_body("rate_limited"),
        status=429,
        headers={"Retry-After": "42"},
    )
    with pytest.raises(XthermaRestRateLimitedError) as exc_info:
        await _client(hass).async_get_data()
    assert exc_info.value.retry_after_s == 42
    assert exc_info.value.locked_out is False


async def test_retry_after_case_insensitive(hass, aioclient_mock):
    """Retry-After must survive lowercase wire names (HTTP/2 normalization)."""
    aioclient_mock.get(
        _VALUES_URL,
        json=_error_body("rate_limited"),
        status=429,
        headers={"retry-after": "7"},
    )
    with pytest.raises(XthermaRestRateLimitedError) as exc_info:
        await _client(hass).async_get_data()
    assert exc_info.value.retry_after_s == 7


@pytest.mark.parametrize("raw", [None, "soon"])
async def test_retry_after_missing_or_unparsable(hass, aioclient_mock, raw):
    """Absent or unparsable Retry-After degrades to None, never crashes."""
    headers = {} if raw is None else {"Retry-After": raw}
    aioclient_mock.get(
        _VALUES_URL, json=_error_body("rate_limited"), status=429, headers=headers
    )
    with pytest.raises(XthermaRestRateLimitedError) as exc_info:
        await _client(hass).async_get_data()
    assert exc_info.value.retry_after_s is None


async def test_429_never_auth_even_with_auth_code(hass, aioclient_mock):
    """Fixed check order: 429 outranks any credential code."""
    aioclient_mock.get(_VALUES_URL, json=_error_body("credential_expired"), status=429)
    with pytest.raises(XthermaRestRateLimitedError):
        await _client(hass).async_get_data()


async def test_timeout_raises_timeout_error(hass, aioclient_mock):
    """Timeout keeps the v1 exception semantics."""

    def raise_timeout(*args, **kwargs):
        raise asyncio.exceptions.TimeoutError

    aioclient_mock.get(_VALUES_URL, side_effect=raise_timeout)
    with pytest.raises(XthermaTimeoutError):
        await _client(hass).async_get_data()


# discovery helpers


async def test_get_account_returns_me_payload(hass, aioclient_mock):
    """GET /me is returned verbatim for the flow's capability probe."""
    me = {
        "user": {"id": "u1", "username": "u"},
        "credential": {
            "key_id": "abcdef012345",
            "name": "HA",
            "scopes": ["devices:read"],
            "status": "grace",
            "expires_at": 1762000000000,
            "device_restriction": None,
        },
    }
    aioclient_mock.get(f"{FERNPORTAL_URL_V2}/me", json=me)
    assert await _client(hass).async_get_account() == me


async def test_list_devices_follows_cursor(hass, aioclient_mock):
    """The cursor is followed to the full list, never first item."""
    page1 = {
        "items": [{"serial_number": f"FP-04-{n}"} for n in range(50)],
        "next_cursor": "c1",
    }
    page2 = {"items": [{"serial_number": "FP-04-999999"}], "next_cursor": None}
    # cursor-carrying matcher first (matcher query must be a subset)
    aioclient_mock.get(
        f"{FERNPORTAL_URL_V2}/devices", json=page2, params={"cursor": "c1"}
    )
    aioclient_mock.get(f"{FERNPORTAL_URL_V2}/devices", json=page1)
    devices = await _client(hass).async_list_devices()
    assert [d["serial_number"] for d in devices] == [
        *[f"FP-04-{n}" for n in range(50)],
        "FP-04-999999",
    ]


@pytest.mark.parametrize("payload", [{}, {"items": "nope"}, {"items": None}])
async def test_list_devices_malformed_raises(hass, aioclient_mock, payload):
    """Malformed /devices body raises the malformed error."""
    aioclient_mock.get(f"{FERNPORTAL_URL_V2}/devices", json=payload)
    with pytest.raises(XthermaRestMalformedError):
        await _client(hass).async_list_devices()


async def test_get_device_returns_payload(hass, aioclient_mock):
    """GET /devices/{sn} (reconfigure probe) is returned verbatim."""
    device = {
        "serial_number": MOCK_SERIAL_NUMBER,
        "device_type": "T4",
        "is_online": True,
    }
    aioclient_mock.get(f"{FERNPORTAL_URL_V2}/devices/{MOCK_SERIAL_NUMBER}", json=device)
    assert await _client(hass).async_get_device(MOCK_SERIAL_NUMBER) == device


async def test_discovery_error_dispatch_uses_same_taxonomy(hass, aioclient_mock):
    """Flow-side helpers map errors with the same code taxonomy (P3)."""
    aioclient_mock.get(
        f"{FERNPORTAL_URL_V2}/me", json=_error_body("insufficient_scope"), status=403
    )
    with pytest.raises(XthermaRestScopeError):
        await _client(hass).async_get_account()


# read-only transport (as v1)


async def test_put_data_read_only(hass, aioclient_mock):
    """Writes are rejected on the REST transport."""
    with pytest.raises(XthermaReadOnlyError):
        await _client(hass).async_put_data(1, None)


async def test_write_windows_none(hass):
    """No write windows on a read-only transport."""
    assert _client(hass).write_windows(None) is None
    assert _client(hass).update_interval().total_seconds() == 61
