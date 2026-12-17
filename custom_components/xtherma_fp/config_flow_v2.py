"""Xtherma Fernportal API v2 config-flow helpers.

Kept out of ``config_flow.py`` because the v2 validation chain (key
pre-check, ``/me`` capability probe, ``/devices`` picker, ``/devices/{sn}``
probe) is shared by four entry points: new-entry create, the v1 -> v2
upgrade, the Modbus -> v2 switch and v2 -> v2 reconfigure, plus reauth.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from .const import (
    API_KEY_PATTERN,
    CONF_SERIAL_NUMBER,
    DOMAIN,
    FERNPORTAL_URL_V2,
    KEY_BLOCKED,
    KEY_CREDENTIAL,
    KEY_DEVICE_RESTRICTION,
    KEY_DEVICE_TYPE,
    KEY_EXPIRES_AT,
    KEY_IS_ONLINE,
    KEY_SCOPES,
    KEY_STATUS,
    KEY_STATUS_GRACE,
)
from .xtherma_client_common import (
    XthermaError,
    XthermaRestApiError,
    XthermaRestAuthError,
    XthermaRestBlockedError,
    XthermaRestDurableForbiddenError,
    XthermaRestMalformedError,
    XthermaRestRateLimitedError,
    XthermaRestScopeError,
    XthermaTimeoutError,
)
from .xtherma_client_rest_v2 import XthermaClientRestV2

_LOGGER = logging.getLogger(__name__)

# portal-confirmed key format; a typo costs zero quota and never feeds the
# failed-attempt counter
_KEY_RE = re.compile(API_KEY_PATTERN)

# the discovery-only device picker needs this scope; a key without it is a
# hard flow error
_DEVICES_READ_SCOPE = "devices:read"

# the portal profile warns 30 days before expiry
_EXPIRY_WARN_MS = 30 * 24 * 3600 * 1000

_HTTP_NOT_FOUND = 404

# blocked error codes -> distinct flow errors
_BLOCKED_ERROR_KEYS = {
    "consent_blocked": "device_blocked_consent",
    "privacy_mode_blocked": "device_blocked_privacy",
}

REST_API_V2_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY, msg="API Key"): str,
    },
)

# blocked rows are not selectable: they surface via the ``blocked``
# description placeholder instead of picker options


def _client(hass: HomeAssistant, api_key: str) -> XthermaClientRestV2:
    """Build a flow-side client (serial irrelevant for /me and /devices)."""
    return XthermaClientRestV2(
        base_url=FERNPORTAL_URL_V2,
        api_key=api_key,
        serial_number="",
        session=aiohttp_client.async_get_clientsession(hass),
    )


# closed-enum code lookups -> distinct config-flow error keys
_AUTH_ERROR_KEYS = {"invalid_credentials": "invalid_credentials"}
_FORBIDDEN_ERROR_KEYS = {
    "twofa_required": "twofa_required",
    "ip_not_allowed": "ip_not_allowed",
    "api_access_disabled": "api_access_disabled",
}
_KIND_ERROR_KEYS: dict[type[XthermaError], str] = {
    XthermaRestScopeError: "insufficient_scope",
    XthermaRestRateLimitedError: "rate_limit",
    XthermaTimeoutError: "timeout",
    XthermaRestMalformedError: "cannot_connect",
}


def _map_error(err: Exception) -> str:
    """Map a client exception to its distinct config-flow error key."""
    if isinstance(err, XthermaRestAuthError):
        # expired/revoked keys are dead -> key_dead; invalid_credentials is
        # its own reauth-adjacent flow error
        return _AUTH_ERROR_KEYS.get(err.code, "key_dead")
    if isinstance(err, XthermaRestBlockedError):
        return _BLOCKED_ERROR_KEYS.get(err.code, "cannot_connect")
    if isinstance(err, XthermaRestDurableForbiddenError):
        return _FORBIDDEN_ERROR_KEYS.get(err.code, "cannot_connect")
    for kind, key in _KIND_ERROR_KEYS.items():
        if isinstance(err, kind):
            return key
    if isinstance(err, XthermaError):
        return "cannot_connect"
    return "unknown"


async def validate_v2_key(
    hass: HomeAssistant,
    api_key: str | None,
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Pre-check the key format and validate it via GET /me.

    Short-circuits a key that can never work without spending further quota:
    ``device_restriction == []`` sees no device and a missing
    ``devices:read`` scope makes the discovery-only picker impossible, so
    both are hard flow errors decided right here.
    """
    if not api_key or not _KEY_RE.fullmatch(api_key):
        return {"base": "invalid_key_format"}, None

    try:
        me = await _client(hass, api_key).async_get_account()
    except Exception as err:  # noqa: BLE001 - taxonomy mapped below
        return {"base": _map_error(err)}, None

    if not isinstance(me, dict):
        return {"base": "cannot_connect"}, None
    credential = me.get(KEY_CREDENTIAL)
    credential = credential if isinstance(credential, dict) else {}

    if credential.get(KEY_DEVICE_RESTRICTION) == []:
        _LOGGER.debug("API v2 key device_restriction is empty")
        return {"base": "no_devices"}, None
    if _DEVICES_READ_SCOPE not in (credential.get(KEY_SCOPES) or []):
        _LOGGER.debug("API v2 key lacks devices:read scope")
        return {"base": "insufficient_scope"}, None
    return {}, me


async def fetch_v2_devices(
    hass: HomeAssistant,
    api_key: str,
) -> tuple[dict[str, str], list[dict[str, Any]] | None]:
    """List the key's devices unfiltered: filters would hide blocked rows.

    A key whose every visible row is blocked can no more complete the picker
    than one that sees nothing: 0 *selectable* devices is the same dead end as
    0 visible, so both hard-fail with ``no_devices`` instead of rendering an
    unusable empty picker.
    """
    try:
        devices = await _client(hass, api_key).async_list_devices()
    except Exception as err:  # noqa: BLE001 - taxonomy mapped below
        return {"base": _map_error(err)}, None
    if not devices:
        _LOGGER.debug("API v2 key sees no devices")
        return {"base": "no_devices"}, None
    if not selectable_serials(devices):
        _LOGGER.debug("API v2 key sees only blocked devices")
        return {"base": "no_devices"}, None
    return {}, devices


async def probe_v2_device(
    hass: HomeAssistant,
    api_key: str,
    serial_number: str,
) -> dict[str, str]:
    """Validate the selected serial via GET /devices/{sn}."""
    try:
        await _client(hass, api_key).async_get_device(serial_number)
    except XthermaRestApiError as err:
        return {
            "base": "device_not_found"
            if err.code == _HTTP_NOT_FOUND
            else _map_error(err)
        }
    except Exception as err:  # noqa: BLE001 - taxonomy mapped below
        return {"base": _map_error(err)}
    return {}


def selectable_serials(devices: list[dict[str, Any]]) -> list[str]:
    """Serials the picker may offer (blocked rows are never selectable)."""
    return [
        serial
        for device in devices
        if isinstance(serial := device.get(CONF_SERIAL_NUMBER), str)
        and not device.get(KEY_BLOCKED)
    ]


def rest_device_schema(devices: list[dict[str, Any]]) -> vol.Schema:
    """Build the device picker: discovery only, no free text."""
    options = [
        SelectOptionDict(
            value=serial,
            label=(
                f"{serial} · {device.get(KEY_DEVICE_TYPE) or '?'} ·"
                f" {'online' if device.get(KEY_IS_ONLINE) else 'offline'}"
            ),
        )
        for device in devices
        if isinstance(serial := device.get(CONF_SERIAL_NUMBER), str)
        and not device.get(KEY_BLOCKED)
    ]
    return vol.Schema(
        {
            vol.Required(CONF_SERIAL_NUMBER, msg="Device"): SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    mode=SelectSelectorMode.LIST,
                ),
            ),
        },
    )


async def device_step_placeholders(
    hass: HomeAssistant,
    devices: list[dict[str, Any]],
    me: dict[str, Any] | None,
) -> dict[str, str]:
    """Build the picker description placeholders (non-blocking pre-warn).

    ``warning`` covers the rotation-grace / near-expiry states, ``blocked``
    lists the rows the picker hides together with their reason (consent /
    privacy) so the user can act in the portal.
    """
    translations = await async_get_translations(
        hass, hass.config.language, "config", {DOMAIN}
    )
    # hassfest allows only step/error/abort/progress under config, so these
    # pre-warn strings live under error with a warning_ prefix; the block
    # breaks are code-side because translation values must not carry
    # leading/trailing whitespace
    base = f"component.{DOMAIN}.config.error"

    warning = ""
    credential = (me or {}).get(KEY_CREDENTIAL)
    credential = credential if isinstance(credential, dict) else {}
    expires_at = credential.get(KEY_EXPIRES_AT)
    if credential.get(KEY_STATUS) == KEY_STATUS_GRACE:
        text = translations.get(f"{base}.warning_grace", "")
        warning = f"\n\n{text}" if text else ""
    elif (
        isinstance(expires_at, (int, float))
        and expires_at - time.time() * 1000 < _EXPIRY_WARN_MS
    ):
        text = translations.get(f"{base}.warning_expiring", "")
        warning = f"\n\n{text}" if text else ""

    blocked = [
        f"{device.get(CONF_SERIAL_NUMBER)} ({device.get(KEY_BLOCKED)})"
        for device in devices
        if device.get(KEY_BLOCKED)
    ]
    blocked_text = ""
    if blocked:
        prefix = translations.get(
            f"{base}.warning_blocked_prefix", "Not selectable (blocked):"
        )
        blocked_text = f"\n\n{prefix} {', '.join(blocked)}"
    return {"warning": warning, "blocked": blocked_text}
