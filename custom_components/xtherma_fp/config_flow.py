"""Config flow for the xtherma integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

try:
    from homeassistant.components.modbus import async_get_temporary_unit
except ImportError:
    # Importing the modbus component transitively imports its Modbus
    # backends (pymodbus / tmodbus), which Home Assistant only installs
    # when the modbus integration is present. This integration does not
    # depend on them (it also supports read-only REST), so the import is
    # guarded: the temporary-unit factory is left as None and re-imported
    # lazily when a Modbus connection is validated.
    async_get_temporary_unit = None

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.selector import (
    BooleanSelector,
    BooleanSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from modbus_connection import ModbusTcpParams

from .config_flow_v2 import (
    REST_API_V2_SCHEMA,
    device_step_placeholders,
    fetch_v2_devices,
    probe_v2_device,
    rest_device_schema,
    selectable_serials,
    validate_v2_key,
)
from .const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODBUSTCP,
    CONF_CONNECTION_RESTAPI,
    CONF_DETECT_EMPTY_MODBUS_DATA,
    CONF_REST_API_VERSION,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL,
    MINOR_VERSION,
    REST_API_VERSION_1,
    REST_API_VERSION_2,
    VERSION,
)
from .pytherma.exceptions import XthermaNotConnectedError
from .xtherma_client_common import (
    XthermaError,
    XthermaRestBusyError,
    XthermaTimeoutError,
)
from .xtherma_client_modbus import XthermaClientModbus
from .xtherma_client_rest import XthermaClientRest

_LOGGER = logging.getLogger(__name__)

_DEF_MODBUS_PORT = 502
_DEF_MODBUS_ADDRESS = 1
_DEF_DETECT_EMPTY_MODBUS_DATA = True


CONNECTION_DATA = {
    vol.Required(CONF_CONNECTION): SelectSelector(
        SelectSelectorConfig(
            options=[
                CONF_CONNECTION_RESTAPI,
                CONF_CONNECTION_MODBUSTCP,
            ],
            mode=SelectSelectorMode.LIST,
            translation_key=CONF_CONNECTION,
        ),
    ),
}


USER_DATA = {
    vol.Required(
        CONF_NAME,
        msg="Entry name",
    ): str,
    **CONNECTION_DATA,
}

BOOLEAN_SELECTOR = BooleanSelector(BooleanSelectorConfig())

OPTIONS_DATA = {
    vol.Optional(
        CONF_DETECT_EMPTY_MODBUS_DATA,
        default=_DEF_DETECT_EMPTY_MODBUS_DATA,
    ): BOOLEAN_SELECTOR,
}


USER_SCHEMA = vol.Schema(USER_DATA)

REST_API_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY, msg="API Key"): str,
    },
)

_MODBUS_DATA = {
    vol.Required(CONF_HOST, default=""): str,
    vol.Required(CONF_PORT, default=_DEF_MODBUS_PORT): vol.All(
        vol.Coerce(int),
        vol.Range(min=0, max=65535),
    ),
    vol.Required(CONF_ADDRESS, default=_DEF_MODBUS_ADDRESS): vol.All(
        vol.Coerce(int),
        NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=255,
                mode=NumberSelectorMode.BOX,
            ),
        ),
    ),
}

# the new-entry Modbus step collects the serial itself: the user step dropped
# the serial field because the v2 path takes it from discovery only
MODBUS_CREATE_SCHEMA = vol.Schema(
    {
        vol.Required(
            CONF_SERIAL_NUMBER,
            msg="Serial Number (FP-XX-XXXXXX)",
        ): str,
        **_MODBUS_DATA,
    },
)

MODBUS_SCHEMA = vol.Schema(_MODBUS_DATA)

OPTIONS_SCHEMA = vol.Schema(OPTIONS_DATA)


def _reconfigure_schema(entry: ConfigEntry) -> vol.Schema:
    """Build the reconfigure hub schema (transport/version switch matrix).

    The ``legacy (v1)`` version selector is gated on the **stored**
    ``rest_api_version == 1``: once an entry is on v2 — or never was on
    REST — the option never appears; rollbacks off v2 go to Modbus or
    delete + re-add.
    """
    fields: dict[vol.Marker, Any] = {
        vol.Required(
            CONF_SERIAL_NUMBER,
            msg="Serial Number (FP-XX-XXXXXX)",
        ): str,
        **CONNECTION_DATA,
    }
    stored_conn = entry.data.get(CONF_CONNECTION, CONF_CONNECTION_RESTAPI)
    if (
        stored_conn == CONF_CONNECTION_RESTAPI
        and entry.data.get(CONF_REST_API_VERSION, REST_API_VERSION_1)
        == REST_API_VERSION_1
    ):
        fields[vol.Optional(CONF_REST_API_VERSION, default=str(REST_API_VERSION_1))] = (
            SelectSelector(
                SelectSelectorConfig(
                    options=[str(REST_API_VERSION_1), str(REST_API_VERSION_2)],
                    mode=SelectSelectorMode.LIST,
                    translation_key=CONF_REST_API_VERSION,
                ),
            )
        )
    return vol.Schema(fields)


def _rest_target_data(
    source: dict[str, Any], version: int, title: str | None
) -> dict[str, Any]:
    """Wholesale REST ``entry.data``: no key of the previous transport survives."""
    return {
        CONF_CONNECTION: CONF_CONNECTION_RESTAPI,
        CONF_REST_API_VERSION: version,
        CONF_SERIAL_NUMBER: source[CONF_SERIAL_NUMBER],
        CONF_NAME: source.get(CONF_NAME) or title,
        CONF_API_KEY: source[CONF_API_KEY],
    }


def _modbus_target_data(source: dict[str, Any], title: str | None) -> dict[str, Any]:
    """Wholesale Modbus ``entry.data``: drops api_key/rest_api_version."""
    return {
        CONF_CONNECTION: CONF_CONNECTION_MODBUSTCP,
        CONF_SERIAL_NUMBER: source[CONF_SERIAL_NUMBER],
        CONF_NAME: source.get(CONF_NAME) or title,
        CONF_HOST: source[CONF_HOST],
        CONF_PORT: source[CONF_PORT],
        CONF_ADDRESS: source[CONF_ADDRESS],
    }


async def _validate_connection(
    data: dict[str, Any],
) -> dict[str, str]:
    _LOGGER.debug("validate connection settings")
    errors = {}

    serial_number = data.get(CONF_SERIAL_NUMBER)
    if serial_number is None or not serial_number.startswith("FP-"):
        errors["base"] = "bad_arguments"

    return errors


async def _validate_rest_api(
    hass: HomeAssistant,
    previous_data: dict[str, Any],
    data: dict[str, Any],
) -> dict[str, str]:
    _LOGGER.debug("validate REST-API settings")
    errors = {}

    api_key = data.get(CONF_API_KEY)
    if not api_key:
        errors["base"] = "bad_arguments"
        return errors

    serial_number = previous_data.get(CONF_SERIAL_NUMBER, "")

    try:
        session = aiohttp_client.async_get_clientsession(hass)
        client = XthermaClientRest(
            url=FERNPORTAL_URL,
            api_key=api_key,
            serial_number=serial_number,
            session=session,
        )
        await client.connect()
        await client.async_get_data()
        await client.disconnect()
    except XthermaRestBusyError:
        _LOGGER.debug("RateLimitError")
        errors["base"] = "rate_limit"
    except XthermaTimeoutError:
        _LOGGER.debug("TimeoutError")
        errors["base"] = "timeout"
    except XthermaError:
        _LOGGER.debug("GeneralError")
        errors["base"] = "cannot_connect"
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Unexpected exception")
        errors["base"] = "unknown"

    if errors:
        _LOGGER.debug("validation unsuccessful (%s)", errors["base"])
    else:
        _LOGGER.debug("validation successful")

    return errors


async def _validate_modbus_tcp(
    hass: HomeAssistant,
    data: dict[str, Any],
) -> dict[str, str]:
    """Check values in data dict."""
    _LOGGER.debug("validate Modbus/TCP settings")
    errors = {}

    host = data.get(CONF_HOST)
    port = data.get(CONF_PORT)
    address = data.get(CONF_ADDRESS)
    if not (
        host and port and address and int(port) == port and int(address) == address
    ):
        errors["base"] = "bad_arguments"
        return errors

    params = ModbusTcpParams(host=host, port=int(port))
    if async_get_temporary_unit is not None:
        factory = async_get_temporary_unit
    else:
        # the modbus component (and its pymodbus requirement) may
        # have become available since this module was imported;
        # import under an alias so the module global is not shadowed
        try:
            from homeassistant.components.modbus import (  # noqa: PLC0415
                async_get_temporary_unit as _temp_unit_factory,
            )
        except ImportError:
            _LOGGER.debug("Modbus component unavailable; cannot validate")
            errors["base"] = "unknown"
            return errors
        factory = _temp_unit_factory

    try:
        # the temporary unit's connection is closed when the context exits;
        # a conflicting link setting on a shared endpoint raises
        # HomeAssistantError (caught below as a general error)
        async with factory(hass, params, int(address)) as unit:
            client = XthermaClientModbus(unit)
            await client.connect()
            await client.async_get_data()
            await client.disconnect()
    except XthermaTimeoutError:
        _LOGGER.debug("TimeoutError")
        errors["base"] = "timeout"
    except XthermaNotConnectedError:
        errors["base"] = "cannot_connect_modbus"
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug("Unexpected exception %s", e)
        errors["base"] = "unknown"

    if errors:
        _LOGGER.debug("validation unsuccessful (%s)", errors["base"])
    else:
        _LOGGER.debug("validation successful")

    return errors


class XthermaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Process config flow."""

    VERSION = VERSION
    MINOR_VERSION = MINOR_VERSION

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> XthermaOptionsFlowHandler:
        """Get the options flow for this handler."""
        return XthermaOptionsFlowHandler()

    _config_data: dict[str, Any]
    _reconfigure_data: dict[str, Any]
    _devices: list[dict[str, Any]]
    _me_info: dict[str, Any] | None
    _v2_prefill_key: str | None
    _reconfigure_v2_key: str

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Process user step: name + connection, no serial."""
        self._config_data = {}
        errors: dict[str, str] = {}

        if user_input is not None:
            # a data-initiated start may already carry a serial; keep the
            # serial dedup/format gate for that case
            if CONF_SERIAL_NUMBER in user_input:
                self._async_abort_entries_match(
                    {CONF_SERIAL_NUMBER: user_input[CONF_SERIAL_NUMBER]}
                )
                errors |= await _validate_connection(user_input)
            if not errors:
                self._config_data.update(user_input)
                connection_type = user_input[CONF_CONNECTION]
                if connection_type == CONF_CONNECTION_RESTAPI:
                    # new REST entries are v2 only; the legacy v1 step
                    # survives only in reconfigure of stored-v1 entries
                    return await self.async_step_rest_api()
                if connection_type == CONF_CONNECTION_MODBUSTCP:
                    return await self.async_step_modbus_tcp()

        return self.async_show_form(
            step_id="user", data_schema=USER_SCHEMA, errors=errors
        )

    async def async_step_rest_api(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Collect and validate the v2 API key via GET /me."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, me = await validate_v2_key(self.hass, user_input.get(CONF_API_KEY))
            if not errors:
                self._config_data.update(user_input)
                errors, devices = await fetch_v2_devices(
                    self.hass, self._config_data[CONF_API_KEY]
                )
                if not errors and devices is not None:
                    self._devices = devices
                    self._me_info = me
                    return await self.async_step_rest_device()

        return self.async_show_form(
            step_id="rest_api",
            data_schema=REST_API_V2_SCHEMA,
            errors=errors,
        )

    async def async_step_rest_device(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Pick the device the v2 entry reads (serial from discovery only)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            serial_number = user_input[CONF_SERIAL_NUMBER]
            errors = await probe_v2_device(
                self.hass, self._config_data[CONF_API_KEY], serial_number
            )
            if not errors:
                # serial dedup on the v2 create path
                self._async_abort_entries_match({CONF_SERIAL_NUMBER: serial_number})
                source = {**self._config_data, CONF_SERIAL_NUMBER: serial_number}
                return self.async_create_entry(
                    title=self._config_data[CONF_NAME],
                    data=_rest_target_data(source, REST_API_VERSION_2, None),
                )

        return self.async_show_form(
            step_id="rest_device",
            data_schema=rest_device_schema(self._devices),
            errors=errors,
            description_placeholders=await device_step_placeholders(
                self.hass, self._devices, self._me_info
            ),
        )

    async def async_step_modbus_tcp(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Process modbus tcp config step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors |= await _validate_connection(user_input)
            if not errors:
                self._async_abort_entries_match(
                    {CONF_SERIAL_NUMBER: user_input[CONF_SERIAL_NUMBER]}
                )
                self._async_abort_entries_match(
                    {
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_PORT: user_input[CONF_PORT],
                    }
                )
                errors |= await _validate_modbus_tcp(
                    self.hass,
                    user_input,
                )
            if not errors:
                self._config_data.update(user_input)
                return self.async_create_entry(
                    title=self._config_data[CONF_NAME],
                    data=self._config_data,
                )

        return self.async_show_form(
            step_id="modbus_tcp",
            data_schema=MODBUS_CREATE_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Start the credential-rotation flow (same entry, same serial)."""
        del user_input
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Paste the rotated key, re-validate via /me, resume polling."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, _ = await validate_v2_key(self.hass, user_input.get(CONF_API_KEY))
            if not errors:
                entry = self._get_reauth_entry()
                # the key lives in plain entry.data as everywhere; same
                # entry, same serial — only the key is rewritten
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_API_KEY: user_input[CONF_API_KEY]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REST_API_V2_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Reconfigure an existing entry (transport/version switch hub)."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()
        self._reconfigure_data = dict(reconfigure_entry.data)

        if user_input is not None:
            self._async_abort_entries_match(
                {CONF_SERIAL_NUMBER: user_input[CONF_SERIAL_NUMBER]}
            )

            # reconfigure collects the serial too, so it must pass the same
            # format gate as before; the Modbus path never probes it,
            # so a malformed serial would otherwise persist silently
            errors |= await _validate_connection(user_input)
            if not errors:
                self._reconfigure_data.update(user_input)
                connection_type = user_input[CONF_CONNECTION]
                if connection_type == CONF_CONNECTION_MODBUSTCP:
                    return await self.async_step_reconfigure_modbus_tcp()
                stored_conn = reconfigure_entry.data.get(
                    CONF_CONNECTION, CONF_CONNECTION_RESTAPI
                )
                stored_v1 = (
                    stored_conn == CONF_CONNECTION_RESTAPI
                    and reconfigure_entry.data.get(
                        CONF_REST_API_VERSION, REST_API_VERSION_1
                    )
                    == REST_API_VERSION_1
                )
                if (
                    stored_v1
                    and int(user_input.get(CONF_REST_API_VERSION, REST_API_VERSION_1))
                    == REST_API_VERSION_1
                ):
                    return await self.async_step_reconfigure_rest_api()
                # v2 chain for every other REST target: v1->v2 upgrade and
                # Modbus->v2 switch (key field starts empty — a v1 token is
                # never a v2 key and no foreign keys are retained) and
                # v2->v2 rotation/re-pick (pre-filled with the entry's own
                # key, always fully re-validated)
                self._v2_prefill_key = (
                    reconfigure_entry.data.get(CONF_API_KEY)
                    if stored_conn == CONF_CONNECTION_RESTAPI and not stored_v1
                    else None
                )
                return await self.async_step_reconfigure_rest_v2()

        # the version selector's options are strings, while the entry
        # migration stamped rest_api_version as an int -> coerce so the
        # dropdown pre-selects the stored value instead of rendering unselected
        suggested = dict(reconfigure_entry.data)
        if (stored_version := suggested.get(CONF_REST_API_VERSION)) is not None:
            suggested[CONF_REST_API_VERSION] = str(stored_version)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _reconfigure_schema(reconfigure_entry), suggested
            ),
            errors=errors,
        )

    async def async_step_reconfigure_rest_api(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Re-enter the legacy v1 token (stored version 1 only)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors |= await _validate_rest_api(
                self.hass, self._reconfigure_data, user_input
            )
            if not errors:
                entry = self._get_reconfigure_entry()
                source = {
                    **self._reconfigure_data,
                    CONF_API_KEY: user_input[CONF_API_KEY],
                }
                return self.async_update_reload_and_abort(
                    entry,
                    data=_rest_target_data(source, REST_API_VERSION_1, entry.title),
                )

        return self.async_show_form(
            step_id="reconfigure_rest_api",
            data_schema=self.add_suggested_values_to_schema(
                REST_API_SCHEMA, self._reconfigure_data
            ),
            errors=errors,
        )

    async def async_step_reconfigure_rest_v2(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """v2 key step shared by v1->v2, Modbus->v2 and v2->v2 reconfigure."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, me = await validate_v2_key(self.hass, user_input.get(CONF_API_KEY))
            if not errors:
                self._reconfigure_v2_key = user_input[CONF_API_KEY]
                errors, devices = await fetch_v2_devices(
                    self.hass, self._reconfigure_v2_key
                )
                if not errors and devices is not None:
                    self._devices = devices
                    self._me_info = me
                    return await self.async_step_reconfigure_rest_device()

        suggested = (
            {CONF_API_KEY: self._v2_prefill_key} if self._v2_prefill_key else None
        )
        return self.async_show_form(
            step_id="reconfigure_rest_v2",
            data_schema=self.add_suggested_values_to_schema(
                REST_API_V2_SCHEMA, suggested
            ),
            errors=errors,
        )

    async def async_step_reconfigure_rest_device(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Pick/confirm the device for a v2 reconfigure (discovery + probe).

        The entry's current serial only pre-selects the picker row: a
        user-typed serial never bypasses discovery; the probe re-validates
        the chosen serial against ``/devices/{sn}``.
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            serial_number = user_input[CONF_SERIAL_NUMBER]
            errors = await probe_v2_device(
                self.hass, self._reconfigure_v2_key, serial_number
            )
            if not errors:
                # target-side dedup; HA excludes the entry being
                # reconfigured from its own abort via the context entry_id
                self._async_abort_entries_match({CONF_SERIAL_NUMBER: serial_number})
                entry = self._get_reconfigure_entry()
                source = {
                    **self._reconfigure_data,
                    CONF_SERIAL_NUMBER: serial_number,
                    CONF_API_KEY: self._reconfigure_v2_key,
                }
                return self.async_update_reload_and_abort(
                    entry,
                    data=_rest_target_data(source, REST_API_VERSION_2, entry.title),
                )

        suggested_serial = self._reconfigure_data.get(CONF_SERIAL_NUMBER)
        suggested = (
            {CONF_SERIAL_NUMBER: suggested_serial}
            if suggested_serial in selectable_serials(self._devices)
            else None
        )
        return self.async_show_form(
            step_id="reconfigure_rest_device",
            data_schema=self.add_suggested_values_to_schema(
                rest_device_schema(self._devices), suggested
            ),
            errors=errors,
            description_placeholders=await device_step_placeholders(
                self.hass, self._devices, self._me_info
            ),
        )

    async def async_step_reconfigure_modbus_tcp(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Process modbus tcp config step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(
                {CONF_HOST: user_input[CONF_HOST], CONF_PORT: user_input[CONF_PORT]}
            )

            errors |= await _validate_modbus_tcp(self.hass, user_input)
            if not errors:
                entry = self._get_reconfigure_entry()
                # wholesale target schema: entering Modbus drops every REST
                # key (api_key included — re-paste on switch-back), no
                # stale foreign keys survive
                source = {**self._reconfigure_data, **user_input}
                return self.async_update_reload_and_abort(
                    entry,
                    data=_modbus_target_data(source, entry.title),
                )

        return self.async_show_form(
            step_id="reconfigure_modbus_tcp",
            data_schema=self.add_suggested_values_to_schema(
                MODBUS_SCHEMA, self._reconfigure_data
            ),
            errors=errors,
        )


class XthermaOptionsFlowHandler(OptionsFlow):
    """Handle an options flow for xtherma_fp."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
