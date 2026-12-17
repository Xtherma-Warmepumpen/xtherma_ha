"""Xtherma Fernportal API v2 runtime error policy tests.

Full-chain tests: aioclient_mock serves the raw wire status/body, the v2
client maps it to the exception taxonomy, and the coordinator applies its
error policy (reauth, Retry-After window, repair issues, bare failures).
"""

import logging
from datetime import datetime, timedelta
from typing import Any

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.xtherma_fp.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_RESTAPI,
    CONF_REST_API_VERSION,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL_V2,
    REST_API_VERSION_2,
    VERSION,
)
from custom_components.xtherma_fp.coordinator import XthermaDataUpdateCoordinator
from tests.const import (
    MOCK_CONFIG_ENTRY_ID,
    MOCK_SERIAL_NUMBER,
    MOCK_V2_API_KEY,
)
from tests.helpers import load_mock_data

_V2_VALUES_URL = f"{FERNPORTAL_URL_V2}/devices/{MOCK_SERIAL_NUMBER}/values"
_BASE_INTERVAL_S = 61  # FERNPORTAL_RATE_LIMIT_S

_V2_VALUES = load_mock_data("rest_v2_response.json")

# Entries the device declares valueless: availability present, != "available",
# qualified by a string reason. Derived from the fixture (same predicate as
# test_client_rest_v2's _V2_UNSERVED_KEYS), so a re-recording that attaches
# or drops a sensor flows through the read_value policy tests without edits.
_UNSERVED_WITH_REASON = {
    item["key"]: item["availability"]
    for item in _V2_VALUES["items"]
    if (av := item.get("availability")) is not None
    and av != "available"
    and isinstance(av, str)
}


def _v2_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_REST_API_VERSION: REST_API_VERSION_2,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_NAME: "test_entry_xtherma_v2",
            CONF_API_KEY: MOCK_V2_API_KEY,
        },
        entry_id=MOCK_CONFIG_ENTRY_ID,
        version=VERSION,
        title="test_entry_xtherma_v2",
        source="user",
    )


def _mock_values(aioclient_mock) -> None:
    aioclient_mock.get(_V2_VALUES_URL, json=_V2_VALUES)


def _mock_error(
    aioclient_mock,
    status: int,
    code: str | None = None,
    *,
    retry_after: int | None = None,
) -> None:
    body: dict[str, Any] = (
        {"error": {"code": code, "message": "portal says no"}}
        if code is not None
        else {"detail": "gateway blew up"}
    )
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}
    aioclient_mock.get(_V2_VALUES_URL, status=status, json=body, headers=headers)


def _mock_timeout(aioclient_mock) -> None:
    aioclient_mock.get(_V2_VALUES_URL, exc=TimeoutError())


async def _setup_v2(hass: HomeAssistant, aioclient_mock) -> MockConfigEntry:
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _coordinator(entry: MockConfigEntry) -> XthermaDataUpdateCoordinator:
    return entry.runtime_data.coordinator


async def _poll(hass: HomeAssistant, fire_at: datetime) -> None:
    async_fire_time_changed(hass, fire_at)
    await hass.async_block_till_done()


def _failed_update(
    coordinator: XthermaDataUpdateCoordinator,
) -> UpdateFailed:
    assert coordinator.last_update_success is False
    exc = coordinator.last_exception
    assert isinstance(exc, UpdateFailed)
    return exc


def _reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list[dict]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"].get("source") == SOURCE_REAUTH
        and flow["context"].get("entry_id") == entry.entry_id
    ]


def _domain_issues(hass: HomeAssistant) -> list[str]:
    return sorted(
        issue_id for (domain, issue_id) in ir.async_get(hass).issues if domain == DOMAIN
    )


def _in_total_id(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{MOCK_CONFIG_ENTRY_ID}-in_total"
    )
    assert entity_id is not None
    return entity_id


# --- 401 credential codes -> ConfigEntryAuthFailed, reauth, stop polling


@pytest.mark.parametrize(
    "code", ["invalid_credentials", "credential_expired", "credential_revoked"]
)
async def test_runtime_auth_code_raises_auth_failed_and_starts_reauth(
    hass, aioclient_mock, code
):
    """Runtime 401 class -> ConfigEntryAuthFailed + reauth flow, no issue."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 401, code)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    assert coordinator.last_update_success is False
    exc = coordinator.last_exception
    assert isinstance(exc, ConfigEntryAuthFailed)
    assert exc.translation_key == "rest_auth_error"
    assert exc.translation_placeholders == {"code": code}
    assert len(_reauth_flows(hass, entry)) == 1
    # auth errors never raise repair issues (reserved for durable 403s)
    assert _domain_issues(hass) == []


async def test_runtime_auth_failure_stops_polling(hass, aioclient_mock):
    """Stop-polling pin for permanent auth failures.

    No reschedule after the auth failure, so the portal's 10-attempts-in-15-min
    lockout budget is never burned by a retry loop.
    """
    await _setup_v2(hass, aioclient_mock)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 401, "credential_expired")
    base = dt_util.utcnow()
    await _poll(hass, base + timedelta(seconds=_BASE_INTERVAL_S + 1))
    assert aioclient_mock.call_count == 1

    # a fully healthy endpoint would be hit again if polling resumed
    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, base + timedelta(seconds=10 * _BASE_INTERVAL_S))
    assert aioclient_mock.call_count == 0


async def test_setup_auth_code_fails_setup_and_starts_reauth(hass, aioclient_mock):
    """Setup-time 401 class -> SETUP_ERROR (no retry loop) + reauth offer."""
    _mock_error(aioclient_mock, 401, "credential_revoked")
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "credential_revoked" in entry.reason
    # single attempt: a setup retry loop would also burn the failed-attempt budget
    assert aioclient_mock.call_count == 1
    assert len(_reauth_flows(hass, entry)) == 1


# --- 403 blocked -> unavailable + actionable message, never reauth


@pytest.mark.parametrize("code", ["consent_blocked", "privacy_mode_blocked"])
async def test_runtime_blocked_unavailable_and_recovers(hass, aioclient_mock, code):
    """Blocked device -> device_blocked_error, entities unavailable, no reauth."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)
    in_total = _in_total_id(hass)
    assert hass.states.get(in_total).state != STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 403, code)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == "device_blocked_error"
    assert hass.states.get(in_total).state == STATE_UNAVAILABLE
    assert _reauth_flows(hass, entry) == []  # blocked is not a credential problem
    assert _domain_issues(hass) == []  # blocked is actionable, not a repair issue

    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))
    assert coordinator.last_update_success is True
    assert hass.states.get(in_total).state != STATE_UNAVAILABLE


# --- durable 403s -> UpdateFailed + repair issue, dismissed on recovery


@pytest.mark.parametrize(
    "code", ["twofa_required", "ip_not_allowed", "api_access_disabled"]
)
async def test_runtime_durable_403_issue_lifecycle(hass, aioclient_mock, code):
    """Repair issue lifecycle for the exact durable-403 codes.

    Raised idempotently, dismissed when a poll recovers.
    """
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 403, code)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == "rest_forbidden_error"
    assert exc.translation_placeholders == {"code": code}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}-{code}")
    assert issue is not None
    assert not issue.is_fixable
    assert _reauth_flows(hass, entry) == []

    # repeating the failure must not duplicate the issue
    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 403, code)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))
    assert _domain_issues(hass) == [f"{entry.entry_id}-{code}"]

    # recovery dismisses it
    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))
    assert coordinator.last_update_success is True
    assert _domain_issues(hass) == []


async def test_runtime_recovery_dismisses_issue_from_previous_instance(
    hass, aioclient_mock
):
    """Dismissal sweeps the closed code set, not just instance state.

    An issue raised outside this coordinator instance (reload, setup retry)
    is still dismissed by the next successful poll.
    """
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{entry.entry_id}-twofa_required",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="twofa_required",
    )
    assert _domain_issues(hass) == [f"{entry.entry_id}-twofa_required"]

    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    assert coordinator.last_update_success is True
    assert _domain_issues(hass) == []


async def test_runtime_insufficient_scope_bare_failure(hass, aioclient_mock):
    """insufficient_scope: bare UpdateFailed — no repair issue, no reauth."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 403, "insufficient_scope")
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == "insufficient_scope_error"
    assert _domain_issues(hass) == []
    assert _reauth_flows(hass, entry) == []


# --- 429 -> distinct messages, Retry-After window, never reauth


@pytest.mark.parametrize(
    ("code", "translation_key"),
    [
        ("rate_limited", "rest_rate_limited_error"),
        ("locked_out", "rest_locked_out_error"),
    ],
)
async def test_runtime_429_distinct_messages(
    hass, aioclient_mock, code, translation_key
):
    """rate_limited vs locked_out carry distinct keys; a 429 is never reauth."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 429, code, retry_after=120)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == translation_key
    assert _reauth_flows(hass, entry) == []
    assert _domain_issues(hass) == []
    # the base interval itself is untouched: the window rides UpdateFailed
    # retry_after, so no restore-on-success bookkeeping exists
    assert coordinator.update_interval == timedelta(seconds=_BASE_INTERVAL_S)


@pytest.mark.parametrize("retry_after", [120, None])
async def test_runtime_429_retry_after_defers_next_poll(
    hass, aioclient_mock, retry_after
):
    """Next poll is deferred by Retry-After (>= base interval), then back to 61 s."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    base = dt_util.utcnow()
    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 429, "rate_limited", retry_after=retry_after)
    await _poll(hass, base + timedelta(seconds=_BASE_INTERVAL_S + 1))
    assert aioclient_mock.call_count == 1
    _failed_update(coordinator)

    # inside the deferral window (120 s, or the 61 s base when the header is
    # absent/unparsable -> clamp): the coordinator stays quiet. The window
    # anchors on the loop time of the failing poll, so the probe stays below
    # the base interval to be inside both windows.
    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, base + timedelta(seconds=_BASE_INTERVAL_S - 6))
    assert aioclient_mock.call_count == 0

    # past the window the poll runs again and the cycle is back to normal
    await _poll(hass, base + timedelta(seconds=_BASE_INTERVAL_S + 71))
    assert aioclient_mock.call_count == 1
    assert coordinator.last_update_success is True
    assert coordinator.update_interval == timedelta(seconds=_BASE_INTERVAL_S)


# --- 404 / 5xx / timeout -> unchanged generic rules


async def test_runtime_404_update_failed(hass, aioclient_mock):
    """device_not_found is not a taxonomy code -> status fallback rest_api_error."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_error(aioclient_mock, 404, "device_not_found")
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == "rest_api_error"
    assert exc.translation_placeholders == {"error": "404"}
    assert _reauth_flows(hass, entry) == []
    assert _domain_issues(hass) == []


@pytest.mark.parametrize(
    ("failure", "translation_key"),
    [
        pytest.param("http", "rest_api_error", id="5xx_status_fallback"),
        pytest.param("timeout", "timeout_error", id="timeout"),
    ],
)
async def test_runtime_5xx_timeout_rules_unchanged(
    hass, aioclient_mock, failure, translation_key
):
    """5xx/timeout keep the v1 rules (no v2 taxonomy involvement)."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    if failure == "http":
        _mock_error(aioclient_mock, 502)  # no error.code -> status fallback
    else:
        _mock_timeout(aioclient_mock)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    exc = _failed_update(coordinator)
    assert exc.translation_key == translation_key
    assert _reauth_flows(hass, entry) == []
    assert _domain_issues(hass) == []


# --- 200 success path: values plus pending-write substitution interplay


async def test_runtime_success_keeps_values_and_empty_pending_writes(
    hass, aioclient_mock
):
    """A healthy v2 poll feeds the mapping.

    The (Modbus-only) pending-write table stays empty because the REST
    transport never records writes.
    """
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    aioclient_mock.clear_requests()
    _mock_values(aioclient_mock)
    await _poll(hass, dt_util.utcnow() + timedelta(seconds=_BASE_INTERVAL_S + 1))

    assert coordinator.last_update_success is True
    assert coordinator._pending_writes == {}  # noqa: SLF001
    assert coordinator.read_value("in_total") == 0.0  # fixture value, no rescale


# --- read_value: device-declared-unavailable vs genuinely absent key

_COORD_LOGGER = "custom_components.xtherma_fp.coordinator"


async def test_read_value_device_declared_unavailable_is_debug(
    hass, aioclient_mock, caplog
):
    """Keys the device declared valueless read silently, never as drift.

    Every key/reason pair comes from the live capture via
    ``_UNSERVED_WITH_REASON``: a re-recording that attaches or drops a
    sensor changes the tested set, never this test.
    """
    assert _UNSERVED_WITH_REASON  # never vacuous: capture must qualify one entry
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    with caplog.at_level(logging.DEBUG, logger=_COORD_LOGGER):
        caplog.clear()
        for key, reason in _UNSERVED_WITH_REASON.items():
            assert coordinator.read_value(key) is None
            assert (
                f'Device declares key="{key}" unavailable availability="{reason}"'
                in caplog.text
            )
        assert "Missing data in coordinator" not in caplog.text


async def test_read_value_genuinely_missing_key_warns(hass, aioclient_mock, caplog):
    """A key absent from data and from the availability map is drift."""
    entry = await _setup_v2(hass, aioclient_mock)
    coordinator = _coordinator(entry)

    with caplog.at_level(logging.WARNING, logger=_COORD_LOGGER):
        caplog.clear()
        assert coordinator.read_value("key_that_does_not_exist") is None
        assert "Missing data in coordinator key=key_that_does_not_exist" in caplog.text
