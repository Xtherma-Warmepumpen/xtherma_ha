"""Xtherma Fernportal API v2 config flow: onboarding, reauth, key validation."""

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.xtherma_fp.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODBUSTCP,
    CONF_CONNECTION_RESTAPI,
    CONF_REST_API_VERSION,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL_V2,
    REST_API_VERSION_2,
    VERSION,
)
from custom_components.xtherma_fp.xtherma_client_common import XthermaReadOnlyError
from tests.const import (
    MOCK_CONFIG_ENTRY_ID,
    MOCK_MODBUS_ADDRESS,
    MOCK_MODBUS_HOST,
    MOCK_MODBUS_PORT,
    MOCK_NAME,
    MOCK_SERIAL_NUMBER,
    MOCK_V2_API_KEY,
)
from tests.helpers import load_mock_data, provide_modbus_data

_ME_URL = f"{FERNPORTAL_URL_V2}/me"
_DEVICES_URL = f"{FERNPORTAL_URL_V2}/devices"
_OTHER_SERIAL = "FP-04-999999"


def _me(**credential_overrides: Any) -> dict[str, Any]:
    credential = {
        "key_id": "abc123456789",
        "name": "HA",
        "scopes": ["devices:read"],
        "status": "active",
        "expires_at": None,
        "device_restriction": None,
        "ip_allowlist": None,
        "created_at": 0,
        "last_used_at": None,
    }
    credential.update(credential_overrides)
    return {"user": {"id": "u1", "username": "u"}, "credential": credential}


def _device(serial: str = MOCK_SERIAL_NUMBER, **overrides: Any) -> dict[str, Any]:
    device: dict[str, Any] = {
        "serial_number": serial,
        "blocked": None,
        "device_type": "T4",
        "firmware_version": "1.2.3",
        "installed": None,
        "cascade": None,
        "is_online": True,
        "has_error": False,
        "last_error_at": None,
    }
    device.update(overrides)
    if device["blocked"] is not None:
        # a blocked row carries only serial + blocked
        device = {
            "serial_number": serial,
            "blocked": device["blocked"],
            "device_type": None,
            "firmware_version": None,
            "installed": None,
            "cascade": None,
            "is_online": None,
        }
    return device


def _error_body(code: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": "Deutsch, nicht Teil des Vertrags"}}


def _mock_me_ok(aioclient_mock) -> None:
    aioclient_mock.get(_ME_URL, json=_me())


def _mock_me_error(aioclient_mock, status: int, code: str | None = None) -> None:
    body = _error_body(code) if code else {"error": {"code": "x", "message": "y"}}
    aioclient_mock.get(_ME_URL, json=body, status=status)


def _mock_devices(aioclient_mock, devices: list[dict[str, Any]]) -> None:
    aioclient_mock.get(_DEVICES_URL, json={"items": devices, "next_cursor": None})


def _mock_device_probe(
    aioclient_mock,
    serial: str = MOCK_SERIAL_NUMBER,
    status: int = 200,
    code: str | None = None,
) -> None:
    url = f"{FERNPORTAL_URL_V2}/devices/{serial}"
    if code is not None:
        aioclient_mock.get(url, json=_error_body(code), status=status)
    else:
        aioclient_mock.get(url, json=_device(serial))


def _mock_values(aioclient_mock, serial: str = MOCK_SERIAL_NUMBER) -> None:
    aioclient_mock.get(
        f"{FERNPORTAL_URL_V2}/devices/{serial}/values",
        json=load_mock_data("rest_v2_response.json"),
    )


def _suggested_value(schema, field: str):
    """Return the suggested_value set on a schema marker, None if absent."""
    for key in schema.schema:
        if getattr(key, "schema", key) == field:
            return (getattr(key, "description", None) or {}).get("suggested_value")
    return None


def _picker_options(schema) -> list[str] | None:
    """Extract the serial options offered by a device picker schema."""
    for key, value in schema.schema.items():
        if getattr(key, "schema", key) == CONF_SERIAL_NUMBER:
            return [
                option["value"] if isinstance(option, dict) else option
                for option in value.config["options"]
            ]
    return None


def _schema_fields(schema) -> dict:
    """Map schema markers to their values by field name."""
    return {getattr(key, "schema", key): value for key, value in schema.schema.items()}


async def _start_user_step(hass, connection: str = CONF_CONNECTION_RESTAPI):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    # the user step has no serial field
    assert _schema_fields(result["data_schema"]).keys() >= {CONF_NAME, CONF_CONNECTION}
    assert CONF_SERIAL_NUMBER not in _schema_fields(result["data_schema"])
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: MOCK_NAME, CONF_CONNECTION: connection}
    )


async def _to_device_step(hass, aioclient_mock, key: str = MOCK_V2_API_KEY):
    result = await _start_user_step(hass)
    assert result["step_id"] == "rest_api"
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device()])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: key}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_device"
    return result


# new v2 REST entry


async def test_v2_create_happy_path_single_device(hass, aioclient_mock):
    """One visible device -> pre-selected picker -> probe -> entry created."""
    result = await _to_device_step(hass, aioclient_mock)
    # single option, pre-selected (1 device -> read-only pre-select)
    assert _picker_options(result["data_schema"]) == [MOCK_SERIAL_NUMBER]
    _mock_device_probe(aioclient_mock)
    _mock_values(aioclient_mock)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_NAME
    # REST target schema, key is plain entry.data
    assert result["data"] == {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: REST_API_VERSION_2,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: MOCK_NAME,
        CONF_API_KEY: MOCK_V2_API_KEY,
    }
    assert any(
        headers.get("Authorization") == f"Bearer {MOCK_V2_API_KEY}"
        for _m, _u, _d, headers in aioclient_mock.mock_calls
    )


async def test_v2_create_picker_multiple_devices(hass, aioclient_mock):
    """With n devices the picker offers every unblocked serial."""
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device(), _device(_OTHER_SERIAL)])
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["step_id"] == "rest_device"
    assert _picker_options(result["data_schema"]) == [MOCK_SERIAL_NUMBER, _OTHER_SERIAL]

    _mock_device_probe(aioclient_mock, _OTHER_SERIAL)
    _mock_values(aioclient_mock, _OTHER_SERIAL)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: _OTHER_SERIAL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SERIAL_NUMBER] == _OTHER_SERIAL


async def test_v2_create_blocked_rows_shown_not_selectable(hass, aioclient_mock):
    """Blocked rows never enter the options; the reason shows via placeholder."""
    _mock_me_ok(aioclient_mock)
    _mock_devices(
        aioclient_mock,
        [_device(), _device(_OTHER_SERIAL, blocked="consent")],
    )
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["step_id"] == "rest_device"
    assert _picker_options(result["data_schema"]) == [MOCK_SERIAL_NUMBER]
    assert _OTHER_SERIAL in result["description_placeholders"]["blocked"]
    assert "consent" in result["description_placeholders"]["blocked"]


async def test_v2_create_expiry_prewarn(hass, aioclient_mock):
    """Status grace pre-warns (non-blocking) in the picker description."""
    aioclient_mock.get(_ME_URL, json=_me(status="grace"))
    _mock_devices(aioclient_mock, [_device()])
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["type"] is FlowResultType.FORM
    assert "grace" in result["description_placeholders"]["warning"]


async def test_v2_create_invalid_key_format_zero_quota(hass, aioclient_mock):
    """Client-side pre-check rejects typos without any portal request."""
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "not-a-v2-key"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_api"
    assert result["errors"] == {"base": "invalid_key_format"}
    assert aioclient_mock.mock_calls == []


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (401, "invalid_credentials", "invalid_credentials"),
        (401, "credential_expired", "key_dead"),
        (401, "credential_revoked", "key_dead"),
        (403, "twofa_required", "twofa_required"),
        (403, "api_access_disabled", "api_access_disabled"),
        (403, "ip_not_allowed", "ip_not_allowed"),
        (403, "insufficient_scope", "insufficient_scope"),
        (429, "rate_limited", "rate_limit"),
        (500, "internal_error", "cannot_connect"),
        (418, "code_from_the_future", "cannot_connect"),
    ],
)
async def test_v2_create_key_step_error_mapping(
    hass, aioclient_mock, status, code, expected
):
    """Every /me error code surfaces its distinct actionable flow error."""
    _mock_me_error(aioclient_mock, status, code)
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_api"
    assert result["errors"] == {"base": expected}


async def test_v2_create_key_timeout_error(hass, aioclient_mock):
    """Timeout maps like v1: distinct timeout key, no entry."""

    def raise_timeout(*args, **kwargs):
        raise asyncio.exceptions.TimeoutError

    aioclient_mock.get(_ME_URL, side_effect=raise_timeout)
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["errors"] == {"base": "timeout"}


async def test_v2_create_scopeless_key_hard_fails(hass, aioclient_mock):
    """A /me response without devices:read short-circuits to insufficient_scope."""
    aioclient_mock.get(_ME_URL, json=_me(scopes=[]))
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["errors"] == {"base": "insufficient_scope"}
    # no /devices request was burned on a key that can never work
    assert [call[1].path for call in aioclient_mock.mock_calls] == ["/api/v2/me"]


async def test_v2_create_empty_device_restriction(hass, aioclient_mock):
    """An empty device_restriction means "no device": hard error, no /devices."""
    aioclient_mock.get(_ME_URL, json=_me(device_restriction=[]))
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["errors"] == {"base": "no_devices"}
    assert [call[1].path for call in aioclient_mock.mock_calls] == ["/api/v2/me"]


async def test_v2_create_no_visible_devices(hass, aioclient_mock):
    """An empty device list is a hard flow error, no free-text."""
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [])
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_api"
    assert result["errors"] == {"base": "no_devices"}


async def test_v2_create_all_devices_blocked_hard_error(hass, aioclient_mock):
    """0 selectable == 0 visible: all-blocked hard-fails, never an empty picker."""
    _mock_me_ok(aioclient_mock)
    _mock_devices(
        aioclient_mock,
        [_device(blocked="consent"), _device(_OTHER_SERIAL, blocked="privacy")],
    )
    result = await _start_user_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_api"  # the unusable picker is never shown
    assert result["errors"] == {"base": "no_devices"}


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (403, "consent_blocked", "device_blocked_consent"),
        (403, "privacy_mode_blocked", "device_blocked_privacy"),
        (404, "device_not_found", "device_not_found"),
        (403, "insufficient_scope", "insufficient_scope"),
    ],
)
async def test_v2_create_probe_errors(hass, aioclient_mock, status, code, expected):
    """The /devices/{sn} probe errors map to distinct picker errors."""
    result = await _to_device_step(hass, aioclient_mock)
    _mock_device_probe(aioclient_mock, status=status, code=code)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rest_device"
    assert result["errors"] == {"base": expected}


async def test_v2_create_serial_dedup_abort(hass, aioclient_mock):
    """The serial dedup abort carries over to the v2 create path."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_HOST: MOCK_MODBUS_HOST,
            CONF_PORT: MOCK_MODBUS_PORT,
            CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
        },
        entry_id="other_entry",
        version=VERSION,
        title="occupant",
        source=SOURCE_USER,
    )
    entry.add_to_hass(hass)

    result = await _to_device_step(hass, aioclient_mock)
    _mock_device_probe(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_v2_create_rest_entry_then_setup_polls(hass, aioclient_mock):
    """The created v2 entry loads and polls /values end to end."""
    result = await _to_device_step(hass, aioclient_mock)
    _mock_device_probe(aioclient_mock)
    _mock_values(aioclient_mock)
    create = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert create["type"] is FlowResultType.CREATE_ENTRY
    # entry is auto-set-up by the flow manager
    await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED


# new-entry Modbus path keeps collecting the serial (in its own step)


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_modbus_create_flow(hass, mock_modbus_tcp_client):
    """Modbus create collects serial+host/port/address and persists the schema."""
    result = await _start_user_step(hass, CONF_CONNECTION_MODBUSTCP)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "modbus_tcp"

    with patch(
        "custom_components.xtherma_fp.config_flow._validate_modbus_tcp",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
                CONF_HOST: MOCK_MODBUS_HOST,
                CONF_PORT: MOCK_MODBUS_PORT,
                CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_NAME: MOCK_NAME,
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_HOST: MOCK_MODBUS_HOST,
        CONF_PORT: MOCK_MODBUS_PORT,
        CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
    }


async def test_modbus_create_bad_serial(hass):
    """The serial format gate moved with the field into the Modbus step."""
    result = await _start_user_step(hass, CONF_CONNECTION_MODBUSTCP)
    with patch(
        "custom_components.xtherma_fp.config_flow._validate_modbus_tcp",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_SERIAL_NUMBER: "SerialNumbersMustBeginWithFP",
                CONF_HOST: MOCK_MODBUS_HOST,
                CONF_PORT: MOCK_MODBUS_PORT,
                CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "modbus_tcp"
    assert result["errors"] == {"base": "bad_arguments"}


# reauth (credential rotation)


def _v2_entry(api_key: str = MOCK_V2_API_KEY) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_REST_API_VERSION: REST_API_VERSION_2,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_NAME: "v2_entry",
            CONF_API_KEY: api_key,
        },
        entry_id=MOCK_CONFIG_ENTRY_ID,
        version=VERSION,
        title="v2_entry",
        source=SOURCE_USER,
    )


async def test_reauth_rotates_key_on_same_entry(hass, aioclient_mock):
    """Paste rotated key -> /me -> entry.data key replaced, reload resumes."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    _mock_me_ok(aioclient_mock)
    rotated = "xth_abc123456789_rotatedsecret"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: rotated}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert entry.data[CONF_API_KEY] == rotated
    assert entry.data[CONF_SERIAL_NUMBER] == MOCK_SERIAL_NUMBER  # same entry+serial
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_invalid_credentials_flow_error(hass, aioclient_mock):
    """The invalid_credentials code during reauth is a form error, never hammering."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reauth_flow(hass)
    _mock_me_error(aioclient_mock, 401, "invalid_credentials")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "xth_abc123456789_brokenbroken"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_credentials"}
    assert entry.data[CONF_API_KEY] == MOCK_V2_API_KEY  # untouched


async def test_reauth_bad_format_zero_quota(hass, aioclient_mock):
    """The pre-check guards reauth too: a typo costs no failed attempt."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reauth_flow(hass)
    before = len(aioclient_mock.mock_calls)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "oops"}
    )
    assert result["errors"] == {"base": "invalid_key_format"}
    # only the /values polls happened, no new portal request from the flow
    assert len(aioclient_mock.mock_calls) == before


async def test_write_on_rest_entry_rejected(hass, aioclient_mock):
    """Capability delta (write half): REST transport rejects every write."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    from homeassistant.components.switch.const import (  # noqa: PLC0415
        DOMAIN as SWITCH_DOMAIN,
    )
    from homeassistant.const import SERVICE_TURN_ON  # noqa: PLC0415
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}-001")
    assert entity_id is not None  # writable entities stay registered

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {"entity_id": entity_id}, blocking=True
        )
    assert isinstance(exc_info.value.__cause__, XthermaReadOnlyError)
