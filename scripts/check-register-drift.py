#!/usr/bin/env python3
"""Detect drift between the Fernportal REST API and the quantity/binding tables.

The vendor confirmed that a value can exist either only in the REST API or
only via Modbus TCP, so the API surface evolves independently of the device
model. This tool captures the set of keys the API currently serves
(live, or from a captured response such as ``tests/fixtures/rest_response.json``,
refreshed via ``tests/fixtures/update.sh``) and diffs it against

- the quantity table (``pytherma.quantities.QUANTITY_BY_KEY``) and
- the REST bindings (``pytherma.bindings.REST_BINDINGS``).

Captures are auto-detected: v1 payloads carry ``telemetry``/``settings``
sections, v2 ``/values`` payloads carry ``items`` (key-set + unit drift;
v2 values are display-unit so no factor comparison applies). A global
``/settings`` catalog cross-check would need the ``settings:read`` scope
the integration deliberately does not require; not implemented.

Modbus-side drift is intentionally not checked: holding registers always
answer, so an unsupported address is indistinguishable from a zero value.

Exit codes: 0 = no drift, 1 = drift found, 2 = capture/usage error.

Usage (from the repository root, in the HA venv)::

    python scripts/check-register-drift.py                  # both captured fixtures (v1 + v2)
    python scripts/check-register-drift.py --fixture F.json # other capture
    python scripts/check-register-drift.py \
        --fixture tests/fixtures/rest_v2_response.json      # v2 capture
    API_KEY=... SERIAL_NO=... python scripts/check-register-drift.py --live
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from custom_components.xtherma_fp.const import FERNPORTAL_URL
from custom_components.xtherma_fp.pytherma.bindings import (
    REST_BINDINGS,
)
from custom_components.xtherma_fp.pytherma.quantities import QUANTITY_BY_KEY

DEFAULT_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "rest_response.json"
DEFAULT_FIXTURE_V2 = REPO_ROOT / "tests" / "fixtures" / "rest_v2_response.json"


def _fetch_live(
    url: str, api_key: str, serial: str, timeout_s: int = 30
) -> dict[str, Any]:
    """Fetch one device response from the live Fernportal API.

    Same request shape as ``xtherma_client_rest.async_get_data``.
    """
    request = urllib.request.Request(  # noqa: S310 - fixed https portal URL
        f"{url}/{serial}",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310 - fixed https portal URL
        response.raise_for_status()
        payload: dict[str, Any] = json.load(response)
        return payload


def _api_entries(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Collect the served entries of a v1 or v2 capture by key.

    v1: ``telemetry`` + ``settings`` sections; v2 ``/values``: ``items``
    (duplicate keys tolerated: an entry with a value always wins over a
    valueless twin of the same key — the value on the device comes from
    the one carrying it). A key served only as a valueless entry still
    counts as served for key-set drift; it surfaces in its own report
    section.
    """
    sections: tuple[str, ...] = (
        ("items",)
        if isinstance(payload.get("items"), list)
        else ("telemetry", "settings")
    )
    entries: dict[str, dict[str, Any]] = {}
    for section in sections:
        for entry in payload.get(section) or []:
            key = entry.get("key")
            if not key:
                continue
            previous = entries.get(key)
            if previous is None or (
                previous.get("value") is None and entry.get("value") is not None
            ):
                entries[key] = entry
    return entries


def _valueless_only(entries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Keys served only as valueless entries, mapped to their qualifier.

    Shape-agnostic: ``value: null`` is the qualifier under every wire
    shape (v1, supported-shape v2, availability-shape v2); the
    qualifier itself (``availability`` / ``unsupported_reason``) is
    reported when the capture carries one.
    """
    return {
        key: entry.get("availability", entry.get("unsupported_reason"))
        for key, entry in entries.items()
        if entry.get("value") is None
    }


def _drift_sections(
    entries: dict[str, dict[str, Any]],
) -> list[tuple[str, list[str]]]:
    """Compare the captured API keys against the quantity and REST binding tables."""
    api_keys = set(entries)
    quantity_keys = set(QUANTITY_BY_KEY)
    rest_api_keys = {binding.resolved_api_key for binding in REST_BINDINGS}
    sections: list[tuple[str, list[str]]] = [
        (
            "exposed via REST but no longer served by the API",
            sorted(rest_api_keys - api_keys),
        ),
        (
            "served by the API but missing a quantity",
            sorted(api_keys - quantity_keys),
        ),
        (
            "served by the API with a known quantity, but missing a REST binding",
            sorted((api_keys & quantity_keys) - rest_api_keys),
        ),
        (
            "REST binding api_key diverges from the quantity key (wire rename)",
            sorted(
                f"{binding.resolved_api_key}: quantity key={binding.quantity.key!r}"
                for binding in REST_BINDINGS
                if binding.api_key is not None
                and binding.api_key != binding.quantity.key
            ),
        ),
    ]

    factor_drift: list[str] = []
    unit_drift: list[str] = []
    for key, entry in sorted(entries.items()):
        quantity = QUANTITY_BY_KEY.get(key)
        if quantity is None:
            continue
        api_factor = str(entry.get("output_factor") or "").strip()
        if api_factor and api_factor != (quantity.factor or ""):
            factor_drift.append(f"{key}: api={api_factor!r} qty={quantity.factor!r}")
        api_unit = str(entry.get("unit") or "").strip()
        if api_unit and quantity.unit and api_unit != quantity.unit:
            unit_drift.append(f"{key}: api={api_unit!r} qty={quantity.unit!r}")
    sections.append(
        ("factor mismatch (API self-description vs quantity table)", factor_drift)
    )
    sections.append(
        ("unit mismatch (API self-description vs quantity table)", unit_drift)
    )
    return sections


def _report_capture(label: str, payload: dict[str, Any]) -> bool | None:
    """Print one capture's drift report; True/False = drift, None = unusable."""
    entries = _api_entries(payload)
    if not entries:
        print(f"{label}: capture contains no telemetry/settings/items entries")
        return None
    sections = _drift_sections(entries)
    drift = any(items for _, items in sections)
    valueless = _valueless_only(entries)
    print(
        f"\n=== {label} ==="
        f"\ncapture: {len(entries)} API keys "
        f"({len(entries) - len(valueless)} with value, "
        f"{len(valueless)} served valueless only), "
        f"quantities: {len(QUANTITY_BY_KEY)}, "
        f"REST bindings: {len(REST_BINDINGS)}"
    )
    for title, items in sections:
        if not items:
            continue
        print(f"\n{title}:")
        for item in items:
            print(f"  {item}")
    if valueless:
        # not drift: the device just doesn't serve these keys yet (e.g. a
        # newer controller software level); their presence in the capture is
        # the point — it shows what a firmware update would unlock
        print("\nserved valueless only (key: qualifier):")
        for key in sorted(valueless):
            print(f"  {key}: {valueless[key]!r}")
    print(f"{label}: {'DRIFT DETECTED' if drift else 'no drift detected'}")
    return drift


def main(argv: list[str] | None = None) -> int:
    """Run the drift check and print a report."""
    parser = argparse.ArgumentParser(
        description=(
            "Detect drift between the Fernportal REST API and the register "
            "map / REST key set. Without --fixture/--live both captured "
            "fixtures (v1 + v2) are checked."
        )
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help=(
            "check only this captured REST response JSON "
            f"(default: {DEFAULT_FIXTURE.name} + {DEFAULT_FIXTURE_V2.name})"
        ),
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "query the live API instead of the fixture (env API_KEY/SERIAL_NO "
            f"or --api-key/--serial, same as {DEFAULT_FIXTURE.parent}/update.sh)"
        ),
    )
    parser.add_argument("--url", help="API base URL (default: integration const)")
    parser.add_argument("--api-key", default=os.environ.get("API_KEY", ""))
    parser.add_argument("--serial", default=os.environ.get("SERIAL_NO", ""))
    args = parser.parse_args(argv)

    captures: list[tuple[str, dict[str, Any]]] = []
    if args.live:
        if not (args.api_key and args.serial):
            print("live mode requires API_KEY/SERIAL_NO (or --api-key/--serial)")
            return 2
        captures.append(
            ("live", _fetch_live(args.url or FERNPORTAL_URL, args.api_key, args.serial))
        )
    elif args.fixture is not None:
        if not args.fixture.is_file():
            print(f"fixture not found: {args.fixture}")
            return 2
        captures.append(
            (str(args.fixture), json.loads(args.fixture.read_text(encoding="utf-8")))
        )
    else:
        # default: both captured transports, so a stale/unchecked v2 capture
        # can never drift silently next to a checked v1 one
        captures.extend(
            (str(fixture), json.loads(fixture.read_text(encoding="utf-8")))
            for fixture in (DEFAULT_FIXTURE, DEFAULT_FIXTURE_V2)
            if fixture.is_file()
        )
        if not captures:
            print(f"no fixtures found ({DEFAULT_FIXTURE}, {DEFAULT_FIXTURE_V2})")
            return 2

    results = [_report_capture(label, payload) for label, payload in captures]
    if all(result is None for result in results):
        return 2
    drift = any(result for result in results if result is not None)
    print("\nDRIFT DETECTED" if drift else "\nno drift detected")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
