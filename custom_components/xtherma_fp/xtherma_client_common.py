"""Common definitions for Xtherma client variants."""

from abc import ABC, abstractmethod
from datetime import timedelta
from typing import ClassVar

from homeassistant.helpers.entity import EntityDescription

from .pytherma.exceptions import XthermaError


class XthermaRestBusyError(XthermaError):
    """Exception indicating busy on REST API read."""

    def __init__(self) -> None:
        """Class constructor."""
        super().__init__("REST API is busy")


class XthermaRestApiError(XthermaError):
    """Exception indicating a REST API error."""

    def __init__(self, code: int) -> None:
        """Class constructor."""
        super().__init__()
        self.code = code


class XthermaRestAuthError(XthermaError):
    """Exception indicating a permanent credential failure (REST v2).

    Covers the codes whose only recovery is a new/rotated key
    (``invalid_credentials``, ``credential_expired``,
    ``credential_revoked``) — the coordinator turns these into
    ``ConfigEntryAuthFailed`` and stops polling.
    """

    #: closed enum of Xtherma Fernportal API v2 error codes mapped to this class
    CODES: ClassVar[frozenset[str]] = frozenset(
        {"invalid_credentials", "credential_expired", "credential_revoked"}
    )

    def __init__(self, code: str) -> None:
        """Class constructor carrying the portal error code."""
        super().__init__(f"REST API credential error: {code}")
        self.code = code


class XthermaRestBlockedError(XthermaError):
    """Exception indicating the device blocks data access (REST v2).

    Portal-side ``consent_blocked`` / ``privacy_mode_blocked``: actionable
    by the user in the portal, never a credential problem.
    """

    #: closed enum of Xtherma Fernportal API v2 error codes mapped to this class
    CODES: ClassVar[frozenset[str]] = frozenset(
        {"consent_blocked", "privacy_mode_blocked"}
    )

    def __init__(self, code: str) -> None:
        """Class constructor carrying the portal error code."""
        super().__init__(f"REST API device blocked: {code}")
        self.code = code


class XthermaRestDurableForbiddenError(XthermaError):
    """Exception indicating a durable 403 state (REST v2).

    Exactly ``twofa_required``, ``ip_not_allowed``, ``api_access_disabled``:
    a repair-issue class, distinct from scope and auth.
    The coordinator's dismiss-on-recovery sweep iterates the same ``CODES``,
    so client dispatch and issue lifecycle share one source for the trio.
    """

    #: closed enum of Xtherma Fernportal API v2 error codes mapped to this class
    CODES: ClassVar[frozenset[str]] = frozenset(
        {"twofa_required", "ip_not_allowed", "api_access_disabled"}
    )

    def __init__(self, code: str) -> None:
        """Class constructor carrying the portal error code."""
        super().__init__(f"REST API access forbidden: {code}")
        self.code = code


class XthermaRestScopeError(XthermaError):
    """Exception indicating the key lacks the endpoint scope (REST v2).

    ``insufficient_scope`` is a hard flow error and a bare runtime
    ``UpdateFailed`` — never a repair issue, never reauth.
    Kept as its own class so flow and coordinator dispatch stay distinct;
    instances deliberately carry no ``code`` (single-code class, dispatch
    is on class identity).
    """

    #: closed enum of Xtherma Fernportal API v2 error codes mapped to this class
    CODES: ClassVar[frozenset[str]] = frozenset({"insufficient_scope"})

    def __init__(self) -> None:
        """Class constructor."""
        super().__init__("REST API insufficient scope")


class XthermaRestRateLimitedError(XthermaError):
    """Exception indicating a 429 on REST v2 (quota or failed-attempt).

    Replaces the generic ``XthermaRestBusyError`` mapping on the v2 path so
    the coordinator can honor ``Retry-After`` and distinguish the lockout
    message; a 429 is never a credential problem.
    """

    def __init__(
        self, retry_after_s: int | None = None, *, locked_out: bool = False
    ) -> None:
        """Class constructor.

        Args:
        ----
            retry_after_s: seconds from the ``Retry-After`` header, ``None``
                when absent or unparsable.
            locked_out: True for ``locked_out`` (failed-attempt lockout),
                False for ``rate_limited`` (quota exhausted).

        """
        super().__init__("REST API rate limited")
        self.retry_after_s = retry_after_s
        self.locked_out = locked_out


class XthermaRestMalformedError(XthermaError):
    """Exception indicating a malformed REST API response."""

    def __init__(self) -> None:
        """Class constructor."""
        super().__init__("malformed REST API response")


class XthermaReadOnlyError(XthermaError):
    """Exception indicating a data is read-only."""

    def __init__(self) -> None:
        """Class constructor."""
        super().__init__()


class XthermaTimeoutError(XthermaError):
    """Exception indicating a communication timeout."""

    def __init__(self) -> None:
        """Class constructor."""
        super().__init__("timeout")


class XthermaClient(ABC):
    """Base class for Xtherma clients."""

    @abstractmethod
    def update_interval(self) -> timedelta:
        """Return update interval for data coordinator."""
        raise NotImplementedError

    @abstractmethod
    async def connect(self) -> None:
        """Connect client to server endpoint."""
        raise NotImplementedError

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect client."""
        raise NotImplementedError

    @abstractmethod
    async def async_get_data(self) -> dict[str, int | float]:
        """Obtain fresh data."""
        raise NotImplementedError

    def unavailable_reasons(self) -> dict[str, str]:
        """Return ``key -> availability reason`` for the last successful poll.

        Transports whose wire contract qualifies valueless entries (REST v2
        ``availability``) override this. The default empty mapping means the
        transport cannot qualify missing data (Modbus, REST v1), so the
        coordinator keeps treating every absent key as an anomaly.
        """
        return {}

    @abstractmethod
    async def async_put_data(self, value: int | float, desc: EntityDescription) -> None:
        """Write data."""
        raise NotImplementedError

    @abstractmethod
    def write_windows(
        self, desc: EntityDescription
    ) -> tuple[timedelta, timedelta] | None:
        """Return the write timing windows for ``desc``.

        The tuple holds ``(read_hold, write_throttle)``: how long the
        read-back is considered stale after an accepted write, and how long
        the device silently discards repeated writes. ``None`` when the
        transport does not accept writes at all.
        """
        raise NotImplementedError

    @abstractmethod
    def get_entity_descriptions(self) -> list[EntityDescription]:
        """Get all entity descriptions."""
        raise NotImplementedError
