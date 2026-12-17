"""v2 entry schema, migration, key storage, setup dispatch tests."""

from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    snapshot_platform,
)

from custom_components.xtherma_fp.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODBUSTCP,
    CONF_CONNECTION_RESTAPI,
    CONF_REST_API_VERSION,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL,
    FERNPORTAL_URL_V2,
    MINOR_VERSION,
    REST_API_VERSION_1,
    REST_API_VERSION_2,
    VERSION,
)
from custom_components.xtherma_fp.coordinator import XthermaDataUpdateCoordinator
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

_V2_VALUES_URL = f"{FERNPORTAL_URL_V2}/devices/{MOCK_SERIAL_NUMBER}/values"
_V1_URL = f"{FERNPORTAL_URL}/{MOCK_SERIAL_NUMBER}"


def _v2_entry(
    title: str = "test_entry_xtherma_v2_config",
    *,
    with_key: bool = True,
    api_key: str | None = None,
) -> MockConfigEntry:
    """Entry on the v2 target schema.

    The key lives in entry.data like the v1 token.
    """
    data: dict[str, Any] = {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: REST_API_VERSION_2,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_NAME: title,
    }
    if with_key:
        data[CONF_API_KEY] = MOCK_V2_API_KEY if api_key is None else api_key
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        entry_id=MOCK_CONFIG_ENTRY_ID,
        version=VERSION,
        title=title,
        source="user",
    )


def _mock_v1(aioclient_mock) -> None:
    aioclient_mock.get(_V1_URL, json=load_mock_data("rest_response.json"))


def _mock_v2(aioclient_mock) -> None:
    aioclient_mock.get(_V2_VALUES_URL, json=load_mock_data("rest_v2_response.json"))


# entry migration (VERSION 1 -> 2)


async def test_migrate_rest_entry_stamps_version(hass, aioclient_mock):
    """A v1 REST entry comes out stamped rest_api_version=1, key untouched."""
    _mock_v1(aioclient_mock)
    data: dict[str, Any] = {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_API_KEY: MOCK_API_KEY,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        entry_id=MOCK_CONFIG_ENTRY_ID,
        version=1,
        title="test_entry_xtherma_config",
        source="user",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == VERSION
    assert entry.minor_version == MINOR_VERSION
    assert dict(entry.data) == {**data, CONF_REST_API_VERSION: REST_API_VERSION_1}


@pytest.mark.parametrize("mock_modbus_tcp_client", provide_modbus_data(), indirect=True)
async def test_migrate_modbus_entry_data_untouched(hass, mock_modbus_tcp_client):
    """A Modbus entry must come out of the migration byte-identical in data."""
    data: dict[str, Any] = {
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
        CONF_HOST: MOCK_MODBUS_HOST,
        CONF_PORT: MOCK_MODBUS_PORT,
        CONF_ADDRESS: MOCK_MODBUS_ADDRESS,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        entry_id=MOCK_CONFIG_ENTRY_ID,
        version=1,
        title="test_entry_xtherma_modbus_config",
        source="user",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == VERSION
    assert dict(entry.data) == data  # byte-identical: no stamp, no rewrite
    assert CONF_REST_API_VERSION not in entry.data


# setup dispatch (rest_api_version == 2 -> v2 client)


async def test_setup_v2_entry_polls_values(hass, aioclient_mock):
    """A hand-seeded v2 entry polls /values and renders states."""
    _mock_v2(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # the key is plain entry.data, read verbatim at dispatch
    assert entry.data[CONF_API_KEY] == MOCK_V2_API_KEY
    # and it rode the bearer header, not the query string
    assert any(
        headers.get("Authorization") == f"Bearer {MOCK_V2_API_KEY}"
        for _method, _url, _data, headers in aioclient_mock.mock_calls
    )
    registry = er.async_get(hass)
    entity_entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert len(entity_entries) > 50
    rendered = [
        state
        for entity_entry in entity_entries
        if (state := hass.states.get(entity_entry.entity_id)) is not None
        and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    ]
    assert len(rendered) > 50


async def test_setup_v2_entry_missing_key_setup_error(hass, aioclient_mock):
    """Absent key in entry.data -> ConfigEntryAuthFailed posture."""
    _mock_v2(aioclient_mock)
    entry = _v2_entry(with_key=False)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "REST API v2 key is missing" in entry.reason
    # the missing key was never attempted against the portal (zero quota cost)
    assert aioclient_mock.mock_calls == []


async def test_setup_v2_entry_empty_key_setup_error(hass, aioclient_mock):
    """Empty-string key is treated as missing, never polled as empty bearer.

    An "api_key": "" must hit the same reauth prompt instead of polling with
    `Bearer ` every cycle and burning the portal's failed-attempt budget.
    """
    _mock_v2(aioclient_mock)
    entry = _v2_entry(with_key=True, api_key="")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "REST API v2 key is missing" in entry.reason
    assert aioclient_mock.mock_calls == []


async def test_setup_v2_first_refresh_auth_failed_reraises(hass, aioclient_mock):
    """P2.5 pin: first-refresh ConfigEntryAuthFailed is re-raised, not NotReady.

    The coordinator's HA base propagates ConfigEntryAuthFailed verbatim from
    ``async_config_entry_first_refresh``; this pins our __init__ try/except
    re-raising it (vs. converting to NotReady, which would retry-poll and
    burn the portal's failed-attempt budget). Patching _async_update_data
    directly because today's coordinator rule table would rewrite a client
    exception into UpdateFailed — the direct auth raise is the P4 change.
    """
    _mock_v2(aioclient_mock)
    entry = _v2_entry()
    entry.add_to_hass(hass)
    with patch.object(
        XthermaDataUpdateCoordinator,
        "_async_update_data",
        side_effect=ConfigEntryAuthFailed("credential_expired"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # SETUP_ERROR (no retry loop) — a retry would burn the failed-attempt budget
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "credential_expired" in entry.reason


# v2 entity output equals v1 (Definition of Done, dual fixture)


async def test_v2_snapshot_equals_v1_snapshot(
    hass, entity_registry, snapshot, aioclient_mock
):
    """v2 entities render like the v1 fixture run on every quantity.

    The v1 run keeps the shared snapshot (byte-identical baseline). The live
    fixtures are 1:1 recordings, so the one known entity-level drift —
    in_total served by v2 only — is pinned exactly; any further per-entity
    divergence fails this test. Entries the v2 capture serves without a
    value (availability says why, derived from the fixture, never named
    here): their entities render unknown on v2, and are exempt
    from the equality loop.
    """
    _mock_v1(aioclient_mock)
    _mock_v2(aioclient_mock)
    title = "test_entry_xtherma_config"

    with patch("custom_components.xtherma_fp._PLATFORMS", [Platform.SENSOR]):
        v1 = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
                CONF_API_KEY: MOCK_API_KEY,
                CONF_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
            },
            entry_id=MOCK_CONFIG_ENTRY_ID,
            version=1,
            title=title,
            source="user",
        )
        v1.add_to_hass(hass)
        await hass.config_entries.async_setup(v1.entry_id)
        await hass.async_block_till_done()
        assert v1.state is ConfigEntryState.LOADED
        registry = er.async_get(hass)
        v1_states = {
            e.entity_id: (s.state, dict(s.attributes))
            for e in er.async_entries_for_config_entry(registry, v1.entry_id)
            if (s := hass.states.get(e.entity_id)) is not None
        }
        assert len(v1_states) > 40  # all sensor-platform entities of the entry
        await snapshot_platform(hass, entity_registry, snapshot, v1.entry_id)
        assert await hass.config_entries.async_unload(v1.entry_id)
        await hass.async_block_till_done()

        v2 = _v2_entry(title=title)
        v2.add_to_hass(hass)
        await hass.config_entries.async_setup(v2.entry_id)
        await hass.async_block_till_done()
        assert v2.state is ConfigEntryState.LOADED

        in_total_id = registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{MOCK_CONFIG_ENTRY_ID}-in_total"
        )
        assert in_total_id is not None
        # known drift: v1 fixture serves null for in_total (no data
        # rendered), while the live v2 fixture reports a real 0.0 — the v1
        # null was a portal bug
        assert v1_states[in_total_id][0] != "0.0"
        assert hass.states.get(in_total_id).state == "0.0"

        # entries the v2 capture serves without a value (availability says
        # why) — derived from the fixture, never named here; the entities
        # render unknown on v2, never 0
        unserved_ids = {
            entity_id
            for item in load_mock_data("rest_v2_response.json")["items"]
            if item.get("value") is None
            or ((av := item.get("availability")) is not None and av != "available")
            if (
                entity_id := registry.async_get_entity_id(
                    Platform.SENSOR, DOMAIN, f"{MOCK_CONFIG_ENTRY_ID}-{item['key']}"
                )
            )
            is not None
        }
        for entity_id in unserved_ids & set(v1_states):
            assert v1_states[entity_id][0] != STATE_UNKNOWN
            assert hass.states.get(entity_id).state == STATE_UNKNOWN

        for entity_id, (state, attributes) in v1_states.items():
            if entity_id in unserved_ids | {in_total_id}:
                continue
            v2_state = hass.states.get(entity_id)
            assert v2_state is not None, entity_id
            assert v2_state.state == state, entity_id
            assert dict(v2_state.attributes) == attributes, entity_id
