# Architecture

This file describes stable repository structure and application architecture.

It should change relatively infrequently.

## Repository Layout

Document the major directories and their responsibilities.

```text
.
├── AGENTS.md              # Agent operating instructions
├── ARCHITECTURE.md        # Stable architectural map (this file)
├── DECISIONS.md           # Durable technical decisions
├── OPEN-API-V2.json       # Vendor OpenAPI 3.0.3 schema (Fernportal API v2, read reference)
├── custom_components/
│   └── xtherma_fp/        # The integration (see Architectural Map)
│       ├── pytherma/      # Vendored device library (quantity/binding model + device accessor)
│       └── translations/  # UI translations (en, de)
├── scripts/               # Developer tooling: setup, develop, lint, release
├── tests/                 # Pytest suite (see Testing Architecture)
├── config/                # Development Home Assistant instance state
└── configuration.yaml     # Development instance config (debug logging)
```

## Architectural Map

- **Entry Point**: [`__init__.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/__init__.py) handles setup, unloading, and entity migration.
- **Configuration**: [`config_flow.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/config_flow.py) manages REST/Modbus setup and validation; [`config_flow_v2.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/config_flow_v2.py) holds the v2 onboarding helpers (`/me` key validation with code-mapped errors, `/devices` picker, `/devices/{sn}` probe, error-code → translation-key dispatch).
- **Data Orchestration**: [`coordinator.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/coordinator.py) implements `DataUpdateCoordinator` with write-blocking logic to prevent stale data overwrites.
- **Base Entity**: [`entity.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/entity.py) provides `XthermaCoordinatorEntity` for shared `unique_id` and icon logic.
- **Platform Implementations**:
    - [`sensor.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/sensor.py)
    - [`binary_sensor.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/binary_sensor.py)
    - [`switch.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/switch.py)
    - [`number.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/number.py)
    - [`select.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/select.py)

## Transport Layer
- **Abstraction**: [`xtherma_client_common.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/xtherma_client_common.py) defines the `XthermaClient` ABC; factor scaling lives in the library's [`scaling.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/pytherma/scaling.py) (`apply_factor` + forward/reverse tables).
- **REST Clients** (dual API version, selected per entry by `entry.data[rest_api_version]`; setup dispatch in `__init__.py`):
    - **v1 (legacy)**: [`xtherma_client_rest.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/xtherma_client_rest.py) — `GET /api/device/{sn}`, parses `{telemetry,settings}`, `int(raw)` + library `apply_factor` (D8: wire values are raw integers). Frozen; no new v1 surface.
    - **v2**: [`xtherma_client_rest_v2.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/xtherma_client_rest_v2.py) — `GET /api/v2/devices/{sn}/values` with `Authorization: Bearer <key>`; items arrive **already in display units**, so the parser accepts JSON numbers natively and **never** applies `apply_factor` (per-version factor policy — double-scaling is the #1 hazard, pinned by the dual-fixture parity test). Per-entry skip of valueless/`null`/non-numeric/bool values (never aborts the poll): `availability` qualifies every entry — `value` is `null` **exactly when** `availability` is anything other than `available` (`unknown`/`hardware`/`version`/`inactive`/`missing`/`no_data` — an **open enum** the spec extends additively, unknown values handled alike and logged raw; logged debug-only, so the device-does-not-serve case stays expected noise and never reaches the mapping); a missing `availability` field tolerantly means available (pre-change wire shape parses unchanged), and same-`key` duplicates (one per controller software level) are discriminated by `availability` — the valueless twin is skipped before its value is read, so it never clobbers the served entry (D19); `pending`/`observed_at` are debug-log only; structured `error.code` maps onto the `XthermaRest*` taxonomy in `xtherma_client_common.py` (429 checked before the code, so rate limiting can never surface as reauth). Requests the full key set (no `keys=` filter — the local binding map filters) and never shortcuts the cursor. Also serves the flow/discovery helpers `async_get_account` (`/me`), `async_list_devices` (`/devices`, cursor-followed to the full list), `async_get_device` (`/devices/{sn}` probe).
    - **Forward compatibility contract:** the v2 API evolves additively only (new fields/endpoints/error codes; existing fields keep name and meaning), so the client ignores unknown fields and dispatches errors on `error.code`, falling back to the HTTP status for unknown codes — no defensive versioning needed.
    - Both are read-only (`async_put_data` → `XthermaReadOnlyError`, `write_windows()` → `None`) and stay `(key, serial)`-pure (per-device, credential-pure): multi-device accounts reuse one key across entries, and a future one-entry-per-key model builds N clients over one key — the client never carries account or entry logic.
- **Modbus Client**: [`xtherma_client_modbus.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/xtherma_client_modbus.py) — thin wrapper over the library's `XthermaFP` on a pre-bound `modbus_connection.ModbusUnit` handle; owns no transport or lifecycle (D4).
- **Polling class**: `manifest.json` declares a single `iot_class: local_polling` for the integration. Accurate for the Modbus transport (local 30 s TCP polling); the REST transport is cloud polling in practice (Fernportal portal, ~61 s interval). The single manifest-level value is kept because a config entry uses exactly one transport and `iot_class` is informational (Bronze tier).
- **Unit acquisition**: `__init__.py` (setup) obtains the unit via `homeassistant.components.modbus.async_get_unit`; `config_flow.py` probes via `async_get_temporary_unit`. Holders of the same `host:port` share one serialized connection; the `modbus` integration owns the link and closes it when the last holding entry unloads.
- **Boundary**: All direct Modbus I/O lives in the `pytherma` library (`XthermaFP`); the integration's mock boundary is `tests/conftest.py` patching `custom_components.xtherma_fp.async_get_unit` with the library's in-memory `FakeUnit`. All other files consume the client via the `XthermaClient` ABC.

## Data Models & IDL Schema
- **Entity Definitions**: [`entity_descriptors.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/entity_descriptors.py) composes the library's binding tables (`MODBUS_BINDINGS` / `REST_BINDINGS`) × `entity_mapping.RENDERINGS` → `MODBUS_DESCRIPTORS` + `ENTITY_DESCRIPTIONS` (explicit REST order).
- **Constants**: [`const.py`](/workspaces/xtherma_ha/custom_components/xtherma_fp/const.py) contains domain keys and REST rate-limit/timeout.
- **Quantity/Binding Model**: lives in the library (`pytherma`: `data_model.py`, `quantities.py` + `quantities_settings.py`/`quantities_telemetry.py` rows, `bindings.py`, `addresses.py`); quantities hold transport-neutral semantics (D5), `bindings.py` resolves pure key-reference tables (`_MODBUS_ROWS`, `_REST_QUANTITY_KEYS`) onto them; `REGISTER_RANGES` / `MODBUS_REGISTER_SIZE` come from `pytherma.addresses`.

## Data Flow

`config_flow` → `__init__.async_setup_entry` builds the client (REST dispatches on `entry.data[rest_api_version]`: `2` → `XthermaClientRestV2`, `1`/absent → legacy `XthermaClientRest`; a v2 entry without key raises `ConfigEntryAuthFailed` → reauth) → `XthermaDataUpdateCoordinator` polls `client.async_get_data()` → platform entities render `coordinator.read_value(key)`. Coordinator error policy (v2 runtime tree): credential codes raise `ConfigEntryAuthFailed` (stops polling, starts reauth), 429 → `UpdateFailed(retry_after=…)` honoring `Retry-After`, consent/privacy blocks → plain `UpdateFailed` (unavailable, no reauth), durable 403s (`twofa_required`/`ip_not_allowed`/`api_access_disabled`) additionally raise/dismiss repair issues on failure/recovery. Writes route via `entity → coordinator.async_write → client.async_put_data`, gated by per-binding write windows (D11): during `write_hold_s` (default 30 s) polls substitute the commanded value to prevent stale device data from overwriting fresh writes, and `async_write` rejects a repeated write inside `write_throttle_s` (60 s; 1800 s for slow registers) up front.

## Known Dependencies
- **Internal**:
    - `pytherma` (vendored device library at `custom_components/xtherma_fp/pytherma/`; version `0.2.0`).
    - `modbus-connection` (`>=4.10.0,<5`; HA core pins `==4.10.0`, production backend tmodbus).
- **External**:
    - Home Assistant Core (`2026.11.0`, pinned in `requirements.txt` and kept aligned with `pytest-homeassistant` in `dev-requirements.txt`).
    - `asyncio` (Standard Library).

## Testing Architecture

- **Framework**: `pytest` + `pytest-asyncio` on Home Assistant's official `pytest-homeassistant[bluetooth]` package; snapshots via `syrupy` with `HomeAssistantSnapshotExtension`.
- **Layout** (`tests/`): `conftest.py` (fixtures), `helpers.py` (register injection + platform helpers), `const.py` (mock credentials), `fixtures/` (REST JSON payloads), `snapshots/` (syrupy `.ambr` baselines).
- **Transport mocking** (fully offline): REST via `aioclient_mock` (`mock_rest_api_client`); Modbus by patching the unit factory (`custom_components.xtherma_fp.async_get_unit`) with the library's in-memory `FakeUnit` (`mock_modbus_tcp_client`); integration lifecycles through `init_integration` / `init_modbus_integration`.
- **Test surface**: per platform (`sensor`, `binary_sensor`, `switch`, `number`, `select`), `config_flow`, coordinator/register mapping (`test_pytherma.py`), descriptor and translation consistency, common client logic.
- **Execution**: `python -m pytest --timeout=10`; regenerate baselines with `--snapshot-update` per affected test file; lint via `scripts/lint` (`ruff format` + `ruff check --fix`).
