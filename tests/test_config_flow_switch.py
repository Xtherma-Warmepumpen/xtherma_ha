"""Reconfigure switch matrix (REST v1/v2/Modbus) + reauth gating tests."""

from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.switch.const import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.xtherma_fp.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODBUSTCP,
    CONF_CONNECTION_RESTAPI,
    CONF_REST_API_VERSION,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL,
    REST_API_VERSION_1,
    REST_API_VERSION_2,
    VERSION,
)
from custom_components.xtherma_fp.xtherma_client_common import XthermaReadOnlyError
from tests.const import (
    MOCK_API_KEY,
    MOCK_CONFIG_ENTRY_ID,
    MOCK_MODBUS_ADDRESS,
    MOCK_MODBUS_HOST,
    MOCK_MODBUS_PORT,
    MOCK_SERIAL_NUMBER,
    MOCK_V2_API_KEY,
)
from tests.helpers import load_mock_data, provide_modbus_data

from .test_config_flow_v2 import (
    _device,
    _error_body,  # noqa: F401 - re-exported mock helpers
    _mock_device_probe,
    _mock_devices,
    _mock_me_error,
    _mock_me_ok,
    _mock_values,
    _picker_options,
    _schema_fields,
    _suggested_value,
)

# the entity keys only the Modbus transport serves (92 vs 88 bindings)
MODBUS_ONLY_KEYS = {"808", "815", "error", "out_total", "x2400", "x2401"}

_OTHER_SERIAL = "FP-04-999999"


def _entry(entry_id: str, title: str, data: dict[str, Any]) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        entry_id=entry_id,
        version=VERSION,
        title=title,
        source="user",
    )


def _v1_entry(title: str = "v1_entry") -> MockConfigEntry:
    return _entry(
        MOCK_CONFIG_ENTRY_ID,
        title,
        {
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        },
    )


def _v2_entry(api_key: str = MOCK_V2_API_KEY) -> MockConfigEntry:
    return _entry(
        MOCK_CONFIG_ENTRY_ID,
        "v2_entry",
        {
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_REST_API_VERSION: REST_API_VERSION_2,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_NAME: "v2_entry",
            CONF_API_KEY: api_key,
        },
    )


def _modbus_entry() -> MockConfigEntry:
    return _entry(
        MOCK_CONFIG_ENTRY_ID,
        "mb_entry",
        {
            CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_HOST: MOCK_MODBUS_HOST,
            CONF_PORT: MOCK_MODBUS_PORT,
            CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
        },
    )


def _mock_v1(aioclient_mock) -> None:
    aioclient_mock.get(
        f"{FERNPORTAL_URL}/{MOCK_SERIAL_NUMBER}",
        json=load_mock_data("rest_response.json"),
    )


async def _load(hass, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def _hub_start(hass, entry: MockConfigEntry):
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    return result


async def _hub_submit(hass, result, conn: str, *, version: str | None = None):
    user_input: dict[str, Any] = {
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_CONNECTION: conn,
    }
    if version is not None:
        user_input[CONF_REST_API_VERSION] = version
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


# selector gating on the reconfigure hub


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_reconfigure_hub_gating(hass, aioclient_mock, mock_modbus_tcp_client):
    """Legacy (v1) appears only while the stored rest_api_version is 1."""
    _mock_v1(aioclient_mock)
    v1 = _v1_entry()
    await _load(hass, v1)
    result = await _hub_start(hass, v1)
    fields = _schema_fields(result["data_schema"])
    assert fields.keys() == {CONF_SERIAL_NUMBER, CONF_CONNECTION, CONF_REST_API_VERSION}
    hass.config_entries.flow.async_abort(result["flow_id"])

    _mock_values(aioclient_mock)
    v2 = _v2_entry()
    await _load(hass, v2)
    result = await _hub_start(hass, v2)
    fields = _schema_fields(result["data_schema"])
    # v2 entries: no version selector at all (v1 upgrade is one-way)
    assert fields.keys() == {CONF_SERIAL_NUMBER, CONF_CONNECTION}
    hass.config_entries.flow.async_abort(result["flow_id"])

    mb = _modbus_entry()
    await _load(hass, mb)
    result = await _hub_start(hass, mb)
    fields = _schema_fields(result["data_schema"])
    # Modbus entries: no version selector (Modbus -> v1 would mint v1 anew)
    assert fields.keys() == {CONF_SERIAL_NUMBER, CONF_CONNECTION}
    # the REST entry point is offered though
    conn_options = fields[CONF_CONNECTION].config["options"]
    assert CONF_CONNECTION_RESTAPI in conn_options
    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_reconfigure_hub_suggests_stored_version_as_str(hass, aioclient_mock):
    """The int stamped by the entry migration must pre-select the str option."""
    _mock_v1(aioclient_mock)
    entry = _entry(
        MOCK_CONFIG_ENTRY_ID,
        "v1_entry",
        {
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            # int as async_migrate_entry stamps it — selector options are "1"/"2"
            CONF_REST_API_VERSION: REST_API_VERSION_1,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        },
    )
    await _load(hass, entry)
    result = await _hub_start(hass, entry)
    fields = _schema_fields(result["data_schema"])
    suggested = _suggested_value(result["data_schema"], CONF_REST_API_VERSION)
    # str suggestion matching an option -> the dropdown renders pre-selected
    assert suggested == str(REST_API_VERSION_1)
    assert suggested in fields[CONF_REST_API_VERSION].config["options"]
    hass.config_entries.flow.async_abort(result["flow_id"])


# v1 -> v2 upgrade (one-way, fresh key, wholesale target schema)


async def test_reconfigure_v1_to_v2_upgrade(hass, aioclient_mock):
    """Choosing 'New API (v2)' runs the full validation chain, rewrites data."""
    _mock_v1(aioclient_mock)
    _mock_values(aioclient_mock)
    entry = _v1_entry()
    await _load(hass, entry)
    entry_id = entry.entry_id

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI, version="2")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_rest_v2"
    # a v1 token is never a v2 key: the field starts empty
    assert _suggested_value(result["data_schema"], CONF_API_KEY) is None

    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device()])
    v2_key = "xth_abc123456789_upgradedkey"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: v2_key}
    )
    assert result["step_id"] == "reconfigure_rest_device"

    _mock_device_probe(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    # wholesale REST v2 target schema; the pasted key replaced the v1 token
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: REST_API_VERSION_2,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "v1_entry",
        CONF_API_KEY: v2_key,
    }
    assert entry.entry_id == entry_id


# Modbus -> v2, including the capability delta


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_modbus_to_v2_capability_delta(
    hass, aioclient_mock, mock_modbus_tcp_client
):
    """Identity survives the switch; Modbus-only entities go unavailable."""
    entry = _modbus_entry()
    await _load(hass, entry)

    registry = er.async_get(hass)
    pre_entities = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    for key in MODBUS_ONLY_KEYS:
        state = hass.states.get(pre_entities[f"{entry.entry_id}-{key}"])
        assert state is not None
        assert state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN), key

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI)
    assert result["step_id"] == "reconfigure_rest_v2"
    # no foreign-key retention — key starts empty
    assert _suggested_value(result["data_schema"], CONF_API_KEY) is None

    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device()])
    _mock_values(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["step_id"] == "reconfigure_rest_device"
    # the entry's own serial pre-selects the picker row
    assert _suggested_value(result["data_schema"], CONF_SERIAL_NUMBER) == (
        MOCK_SERIAL_NUMBER
    )

    _mock_device_probe(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()

    # host/port/address dropped — pure REST v2 target schema
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: REST_API_VERSION_2,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "mb_entry",
        CONF_API_KEY: MOCK_V2_API_KEY,
    }
    assert entry.state is ConfigEntryState.LOADED

    # identity-preserving: same entity ids and device identifier
    post_entities = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    for unique_id, entity_id in pre_entities.items():
        assert post_entities[unique_id] == entity_id
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert any(d.identifiers == {(DOMAIN, entry.entry_id)} for d in devices)

    # capability delta is visible, not fatal
    for key in MODBUS_ONLY_KEYS:
        state = hass.states.get(post_entities[f"{entry.entry_id}-{key}"])
        assert state is not None
        assert state.state == STATE_UNAVAILABLE, key

    # writes on the REST transport are rejected, entities stay registered
    switch_id = post_entities[f"{entry.entry_id}-001"]
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {"entity_id": switch_id}, blocking=True
        )
    assert isinstance(exc_info.value.__cause__, XthermaReadOnlyError)

    # switch-back to Modbus recovers the Modbus-only entities
    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_MODBUSTCP)
    assert result["step_id"] == "reconfigure_modbus_tcp"
    with patch(
        "custom_components.xtherma_fp.config_flow._validate_modbus_tcp",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: MOCK_MODBUS_HOST,
                CONF_PORT: MOCK_MODBUS_PORT,
                CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()

    # the switch to Modbus drops api_key + rest_api_version (target schema)
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "mb_entry",
        CONF_HOST: MOCK_MODBUS_HOST,
        CONF_PORT: MOCK_MODBUS_PORT,
        CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
    }
    for key in MODBUS_ONLY_KEYS:
        state = hass.states.get(post_entities[f"{entry.entry_id}-{key}"])
        assert state is not None
        assert state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN), key


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_modbus_to_v2_abort_leaves_entry_intact(
    hass, aioclient_mock, mock_modbus_tcp_client
):
    """A failed cloud validation never breaks the running Modbus entry."""
    entry = _modbus_entry()
    await _load(hass, entry)
    before = dict(entry.data)

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI)
    _mock_me_error(aioclient_mock, 401, "credential_expired")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "xth_abc123456789_deaddeaddead"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "key_dead"}

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    assert dict(entry.data) == before  # byte-identical
    assert entry.state is ConfigEntryState.LOADED


# switch to Modbus from the reauth state — leaving REST never re-validates
# REST — the setup-failed escape hatch


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_escape_from_reauth_state(hass, aioclient_mock, mock_modbus_tcp_client):
    """A v2 entry stuck in reauth escapes to Modbus without touching REST."""
    entry = _entry(
        MOCK_CONFIG_ENTRY_ID,
        "v2_entry",
        {
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_REST_API_VERSION: REST_API_VERSION_2,
            CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            CONF_NAME: "v2_entry",
            # no api_key: setup raises ConfigEntryAuthFailed -> reauth state
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert aioclient_mock.mock_calls == []  # auth guard fired before any request

    # HA core applies no entry-state gate to reconfigure flows — the escape
    # is available while the entry sits in the reauth state
    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_MODBUSTCP)
    assert result["step_id"] == "reconfigure_modbus_tcp"
    with patch(
        "custom_components.xtherma_fp.config_flow._validate_modbus_tcp",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: MOCK_MODBUS_HOST,
                CONF_PORT: MOCK_MODBUS_PORT,
                CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    # reload via the Modbus mock recovers the entry; wholesale target schema
    assert entry.state is ConfigEntryState.LOADED
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "v2_entry",
        CONF_HOST: MOCK_MODBUS_HOST,
        CONF_PORT: MOCK_MODBUS_PORT,
        CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
    }
    # the whole escape ran with zero REST requests (no /me, no probe)
    assert aioclient_mock.mock_calls == []


# v2 -> v2 same-transport reconfigure: pre-filled, always re-validated


async def test_v2_key_rotation_prefilled_and_revalidated(hass, aioclient_mock):
    """v2->v2 pre-fills the entry's own key yet fully re-validates."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    await _load(hass, entry)

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI)
    assert result["step_id"] == "reconfigure_rest_v2"
    # same-transport: the entry's current key pre-fills the field
    assert _suggested_value(result["data_schema"], CONF_API_KEY) == MOCK_V2_API_KEY

    # the pre-filled key is still put through the whole validation chain again
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device()])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["step_id"] == "reconfigure_rest_device"
    assert _picker_options(result["data_schema"]) == [MOCK_SERIAL_NUMBER]

    _mock_device_probe(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER}
    )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()
    assert entry.data[CONF_API_KEY] == MOCK_V2_API_KEY
    assert entry.data[CONF_REST_API_VERSION] == REST_API_VERSION_2


async def test_v2_reconfig_hides_gone_serial_preselect(hass, aioclient_mock):
    """A serial no longer visible to the key never pre-selects."""
    _mock_values(aioclient_mock)
    entry = _v2_entry()
    await _load(hass, entry)

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI)
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device(_OTHER_SERIAL)])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    assert result["step_id"] == "reconfigure_rest_device"
    assert _picker_options(result["data_schema"]) == [_OTHER_SERIAL]
    assert _suggested_value(result["data_schema"], CONF_SERIAL_NUMBER) is None


# target-side dedup


async def test_reconfigure_rest_dedup_collides_with_other_entry(hass, aioclient_mock):
    """Entering REST aborts on a serial owned by another entry (self excluded)."""
    aioclient_mock.get(
        f"{FERNPORTAL_URL}/{_OTHER_SERIAL}",
        json=load_mock_data("rest_response.json"),
    )
    _mock_v1(aioclient_mock)
    occupant = _entry(
        "occupant_entry",
        "occupant",
        {
            CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_SERIAL_NUMBER: _OTHER_SERIAL,
        },
    )
    occupant_data_before = dict(occupant.data)
    await _load(hass, occupant)

    _mock_values(aioclient_mock)
    entry = _v2_entry()
    await _load(hass, entry)
    before = dict(entry.data)

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI)
    _mock_me_ok(aioclient_mock)
    _mock_devices(aioclient_mock, [_device(), _device(_OTHER_SERIAL)])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: MOCK_V2_API_KEY}
    )
    _mock_device_probe(aioclient_mock, _OTHER_SERIAL)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERIAL_NUMBER: _OTHER_SERIAL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(entry.data) == before  # nothing written on abort

    # same-serial self: switching to REST under the entry's own serial is
    # NOT a collision (pinned by the switch test above); the occupant stays
    # untouched too
    assert dict(occupant.data) == occupant_data_before


# Modbus same-transport reconfigure must not trip its own host/port dedup


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_modbus_self_reconfigure_host_port_ok(hass, mock_modbus_tcp_client):
    """Reconfiguring host/port on a Modbus entry excludes itself."""
    entry = _modbus_entry()
    await _load(hass, entry)

    result = await _hub_start(hass, entry)
    result = await _hub_submit(hass, result, CONF_CONNECTION_MODBUSTCP)
    assert result["step_id"] == "reconfigure_modbus_tcp"
    with patch(
        "custom_components.xtherma_fp.config_flow._validate_modbus_tcp",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: MOCK_MODBUS_HOST,
                CONF_PORT: MOCK_MODBUS_PORT,
                CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "mb_entry",
        CONF_HOST: MOCK_MODBUS_HOST,
        CONF_PORT: MOCK_MODBUS_PORT,
        CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
    }


# v1 stored entries keep the legacy token step (v1 stays reachable there)


async def test_v1_reconfigure_offers_legacy_version(hass, aioclient_mock):
    """The version selector for stored-v1 entries labels legacy (v1)."""
    _mock_v1(aioclient_mock)
    entry = _v1_entry()
    await _load(hass, entry)

    result = await _hub_start(hass, entry)
    fields = _schema_fields(result["data_schema"])
    version_options = fields[CONF_REST_API_VERSION].config["options"]
    assert version_options == [str(REST_API_VERSION_1), str(REST_API_VERSION_2)]

    # choosing legacy (v1) keeps today's token-only reconfigure step
    result = await _hub_submit(hass, result, CONF_CONNECTION_RESTAPI, version="1")
    assert result["step_id"] == "reconfigure_rest_api"
    with patch(
        "custom_components.xtherma_fp.config_flow._validate_rest_api",
        return_value={},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "rotated_v1_token"}
        )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()
    assert dict(entry.data) == {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: REST_API_VERSION_1,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: "v1_entry",
        CONF_API_KEY: "rotated_v1_token",
    }
