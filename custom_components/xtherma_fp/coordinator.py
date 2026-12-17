"""DataUpdater for Xtherma Fernportal cloud integration."""

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
)
from .pytherma.exceptions import (
    XthermaModbusBusyError,
    XthermaModbusEmptyDataError,
    XthermaModbusError,
    XthermaModbusReadOnlyError,
    XthermaNotConnectedError,
)
from .xtherma_client_common import (
    XthermaClient,
    XthermaReadOnlyError,
    XthermaRestApiError,
    XthermaRestAuthError,
    XthermaRestBlockedError,
    XthermaRestBusyError,
    XthermaRestDurableForbiddenError,
    XthermaRestRateLimitedError,
    XthermaRestScopeError,
    XthermaTimeoutError,
)

if TYPE_CHECKING:
    from . import XthermaConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class _PendingWrite:
    """In-flight bookkeeping for a write accepted by the device.

    Two independent device-behavior windows, per register (see
    :class:`pytherma.data_model.ModbusBinding`):

    * ``held_until`` — read-back is considered stale until then; polls
      substitute ``value`` so the old device value does not flicker back.
    * ``throttled_until`` — the device silently discards repeated writes
      until then; further writes are rejected up front instead of being
      sent and lost.
    """

    value: int | float
    held_until: float
    throttled_until: float


@dataclass(frozen=True)
class _ErrorRule:
    """Maps an exception type to an HA translation key."""

    exc_type: type[Exception]
    translation_key: str
    extra_placeholders: Callable[[Exception], dict[str, str]] | None = None


def _error_str(err: Exception) -> dict[str, str]:
    return {"error": str(err)}


def _error_code(err: Exception) -> dict[str, str]:
    return {"error": str(cast("XthermaRestApiError", err).code)}


# Ordered read-path error rules; first isinstance match wins, so more
# specific exception types must precede their base types.
_READ_ERROR_RULES: tuple[_ErrorRule, ...] = (
    _ErrorRule(XthermaModbusBusyError, "modbus_read_busy_error"),
    _ErrorRule(XthermaRestBusyError, "rest_read_busy_error"),
    # Xtherma Fernportal API v2 taxonomy: blocked is actionable in the
    # portal, scope is a bare failure (never reauth, never a repair issue); the
    # auth / rate-limit / durable-403 classes need side effects and are
    # handled as explicit except branches in _async_update_data instead.
    _ErrorRule(XthermaRestBlockedError, "device_blocked_error"),
    _ErrorRule(XthermaRestScopeError, "insufficient_scope_error"),
    _ErrorRule(XthermaTimeoutError, "timeout_error"),
    _ErrorRule(XthermaNotConnectedError, "not_connected_error"),
    _ErrorRule(XthermaRestApiError, "rest_api_error", _error_code),
    _ErrorRule(XthermaModbusError, "modbus_read_error", _error_str),
)
_GENERAL_READ_ERROR = _ErrorRule(Exception, "general_error", _error_str)

# Ordered write-path error rules; all write placeholders carry entity_id.
_WRITE_ERROR_RULES: tuple[_ErrorRule, ...] = (
    _ErrorRule(XthermaReadOnlyError, "rest_read_only_error"),
    _ErrorRule(XthermaModbusReadOnlyError, "modbus_read_only_error"),
    _ErrorRule(XthermaModbusBusyError, "modbus_write_busy_error"),
    _ErrorRule(XthermaNotConnectedError, "modbus_write_not_connected_error"),
    _ErrorRule(XthermaModbusError, "modbus_write_error", _error_str),
)


def _match_error(err: Exception, rules: tuple[_ErrorRule, ...]) -> _ErrorRule | None:
    for rule in rules:
        if isinstance(err, rule.exc_type):
            return rule
    return None


class XthermaDataUpdateCoordinator(DataUpdateCoordinator[dict[str, int | float]]):
    """Regularly Fetches data from API client."""

    _client: XthermaClient

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: "XthermaConfigEntry",
        client: XthermaClient,
    ) -> None:
        """Class constructor."""
        self._client = client
        update_interval = client.update_interval()
        self._pending_writes: dict[str, _PendingWrite] = {}
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=update_interval,
        )

    async def close(self) -> None:
        """Terminate usage."""
        _LOGGER.debug("Coordinator close")
        await self._client.disconnect()

    async def _async_setup(self) -> None:
        """Set up the coordinator."""
        _LOGGER.debug("Coordinator _async_setup")
        await self._client.connect()

    async def _async_update_data(self) -> dict[str, int | float]:
        result: dict[str, int | float] = {}
        self._purge_expired_writes()
        try:
            _LOGGER.debug("Coordinator requesting new data")
            client_data = await self._client.async_get_data()
            for key, value in client_data.items():
                pending_write = self._is_blocked(key)
                if pending_write is not None:
                    result[key] = pending_write
                    _LOGGER.debug(
                        'Skipping update of key="%s" due to pending write',
                        key,
                    )
                else:
                    result[key] = value
        except XthermaModbusEmptyDataError as err:
            if not self.data:
                # Never received usable data: hard-fail so HA retries setup.
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="modbus_data_empty_error",
                ) from err
            # Soft failure: a responding device sent a bogus all-zero block.
            # Keep the last known values; entities render normally instead of
            # flapping to unavailable on this transient read.
            _LOGGER.error(  # noqa: TRY400
                "Ignoring empty device data, keeping last known values: %s",
                err,
            )
            return self.data
        except XthermaRestAuthError as err:
            # stop polling now: the coordinator does not
            # reschedule after ConfigEntryAuthFailed, so the portal's
            # failed-attempt budget (10 in 15 min -> lockout) is never spent
            # by a retry loop; HA offers a new key via reauth (runtime) or
            # fails setup with the reauth notification (first refresh)
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="rest_auth_error",
                translation_placeholders={"code": err.code},
            ) from err
        except XthermaRestRateLimitedError as err:
            # a 429 is never a credential problem;
            # the no-retry window rides the core-native UpdateFailed
            # retry_after, clamped to the quota-safe base interval
            retry_after: float | None = None
            if err.retry_after_s is not None:
                retry_after = max(
                    float(err.retry_after_s),
                    self._client.update_interval().total_seconds(),
                )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=(
                    "rest_locked_out_error"
                    if err.locked_out
                    else "rest_rate_limited_error"
                ),
                retry_after=retry_after,
            ) from err
        except XthermaRestDurableForbiddenError as err:
            # durable 403 states: UpdateFailed alone would
            # retry forever in silence, so raise an actionable repair issue
            # too (dismissed when a poll recovers)
            self._async_create_repair_issue(err.code)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rest_forbidden_error",
                translation_placeholders={"code": err.code},
            ) from err
        except Exception as err:
            rule = _match_error(err, _READ_ERROR_RULES) or _GENERAL_READ_ERROR
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=rule.translation_key,
                translation_placeholders=(
                    rule.extra_placeholders(err) if rule.extra_placeholders else {}
                ),
            ) from err
        self._async_dismiss_repair_issues()
        _LOGGER.debug(
            "coordinator processed %d/%d values",
            len(result),
            len(client_data),
        )
        return result

    def get_entity_descriptions(self) -> list[EntityDescription]:
        """Get all entity descriptions."""
        return self._client.get_entity_descriptions()

    def _async_create_repair_issue(self, code: str) -> None:
        """Raise (or keep) the per-code repair issue for a durable 403.

        Called on every durable-403 poll; ``async_create_issue`` is
        idempotent, so re-raising the same code does not duplicate.
        """
        if self.config_entry is None:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{self.config_entry.entry_id}-{code}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=code,
        )

    def _async_dismiss_repair_issues(self) -> None:
        """Dismiss durable-403 repair issues for this entry.

        Sweeps the closed ``XthermaRestDurableForbiddenError.CODES`` set (the
        same one the client dispatches on) on every successful poll rather
        than only instance-tracked ids, so an issue raised by a previous
        coordinator instance (reload, setup retry) cannot outlive recovery.
        Deleting absent ids is a documented no-op.
        """
        if self.config_entry is None:
            return
        for code in XthermaRestDurableForbiddenError.CODES:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{self.config_entry.entry_id}-{code}"
            )

    def _purge_expired_writes(self) -> None:
        """Drop pending writes whose hold and throttle windows both passed.

        Entries are otherwise only observed by the keys a poll happens to
        carry; this keeps the table bounded regardless of payload contents.
        """
        if not self._pending_writes:
            return
        now = time.monotonic()
        self._pending_writes = {
            key: pending
            for key, pending in self._pending_writes.items()
            if now < pending.held_until or now < pending.throttled_until
        }

    def _record_write(
        self,
        key: str,
        value: int | float,
        hold: timedelta,
        throttle: timedelta,
    ) -> None:
        """Record an accepted write and its two device-behavior windows."""
        now = time.monotonic()
        _LOGGER.debug(
            "Recorded write for key %s (hold %ds, throttle %ds)",
            key,
            hold.total_seconds(),
            throttle.total_seconds(),
        )
        self._pending_writes[key] = _PendingWrite(
            value=value,
            held_until=now + hold.total_seconds(),
            throttled_until=now + throttle.total_seconds(),
        )

    def _is_blocked(self, key: str) -> int | float | None:
        """Test if device-side processing for key is in progress."""
        # check if any keys are blocked
        if not self._pending_writes:
            return None
        # check if our key might be blocked
        pending = self._pending_writes.get(key)
        if pending is None:
            return None
        now = time.monotonic()
        if now > pending.held_until:
            # hold time expired, the read-back is trustworthy again
            return None
        # key is within its read-hold window
        return pending.value

    async def async_write(self, entity: Entity, value: int | float) -> None:
        """Write ``value`` for ``entity``, then hold its reads.

        A repeated write inside the register's throttle window is rejected
        up front: the device discards such writes silently, so sending them
        would leave the UI optimistically showing a value the device never
        accepted. The throttle state is in-memory only and resets on reload.
        """
        desc = entity.entity_description
        now = time.monotonic()
        pending = self._pending_writes.get(desc.key)
        if pending is not None and now < pending.throttled_until:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_throttled_error",
                translation_placeholders={
                    "entity_id": entity.entity_id,
                    "seconds": str(math.ceil(pending.throttled_until - now)),
                },
            )
        try:
            await self._client.async_put_data(desc=desc, value=value)
        except Exception as err:
            rule = _match_error(err, _WRITE_ERROR_RULES)
            if rule is None:
                raise
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=rule.translation_key,
                translation_placeholders={
                    **(rule.extra_placeholders(err) if rule.extra_placeholders else {}),
                    "entity_id": entity.entity_id,
                },
            ) from err
        windows = self._client.write_windows(desc)
        if windows is not None:
            hold, throttle = windows
            self._record_write(desc.key, value, hold, throttle)

    def read_value(self, key: str) -> int | float | None:
        """Read a value from us."""
        if self.data is None:
            return None
        if not self.last_update_success:
            return None
        value = self.data.get(key)
        if value is None:
            reason = self._client.unavailable_reasons().get(key)
            if reason is not None:
                # device declared this key unavailable on the last poll:
                # expected, debug-only — the warning stays a pure
                # drift/contract-violation signal
                _LOGGER.debug(
                    'Device declares key="%s" unavailable availability="%s"',
                    key,
                    reason,
                )
            else:
                _LOGGER.warning("Missing data in coordinator key=%s", key)
        return value
