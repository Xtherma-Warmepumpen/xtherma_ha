## Obtain testing data from FP

v1 (legacy token):

```
curl -H "Authorization: Bearer ..." https://fernportal.xtherma.de/api/device/FP-XX-XXXXXX
```

v2 (API key; this is what `tests/fixtures/update_v2.sh` records):

```
curl -H "Authorization: Bearer xth_..." https://fernportal.xtherma.de/api/v2/devices/FP-XX-XXXXXX/values
```

Some tests expect a specific order and some specific values.

## API v2 reference sources

- OpenAPI 3.0.3 schema (`Xtherma Fernportal API v2` 2.0) — kept in the repo
  as [`OPEN-API-V2.json`](OPEN-API-V2.json). Upstream source:
  `https://fernportal.xtherma.de/api/v2/openapi.json`
- Docs page (supersedes the removed HTML copy):
  `https://fernportal.xtherma.de/api/v2/docs/`

Both upstream URLs require a **portal login** — an API key is not sufficient
(the API answers 403 `login_required`), so fetch them from a browser session.

## API v2 wire conventions (for future endpoint work)

- Timestamps are integers in Unix epoch **milliseconds** (UTC); pure dates
  (e.g. `installed`) are `"YYYY-MM-DD"`; controller `datetime` settings are
  pump-local `"YYYY-MM-DDTHH:MM"` **without timezone** (the pump keeps its own
  clock incl. DST).
- Numbers are JSON numbers, never strings; every field of an entry is always
  present, `null` when without a value. The value shape is determined by the
  entry's `type` — vocabulary of 8 types: `number`, `enum`, `switch`
  (tri-state 0/1/2), `boolean`, `bits` (labels of set bits), `string`,
  `datetime`, `timer` (weekly program rows).
- Every `/values`/`/settings` entry carries `availability` (`available` |
  `unknown` | `hardware` | `version` | `inactive` | `missing` | `no_data`
  — **open enum**, the spec extends it additively and requires unknown
  values to be handled like any other valueless entry): `value` is `null`
  **exactly when** `availability` is not `available` — every null value is
  qualified with a reason. With availability != `available` the entry's
  `value`, `label` and `observed_at` are `null` and `pending` is `false`,
  while `name`, `type`, `unit`, `min`, `max`, `options` and `readonly`
  are populated as usual (the parser still guards `value == null` on every
  entry). One `key` can have several entries (e.g. one per controller
  software level); the API returns **all** of them and `availability`
  tells which one applies (integration policy: DECISIONS D19 — valueless
  entries skip debug-only, missing field tolerantly means available, the
  valueless twin never clobbers the served value). Filters on
  `/devices/{sn}/settings` + `/values`: `keys=`, `readonly=`,
  `availability=` (comma-separated enum values; unknown value → 400); the
  server `availability` filter is deliberately **not** used (fetch-all
  posture — valueless rows are the free "what unlocks after a firmware
  update" visibility). `unknown_keys` (only ever non-empty with `keys=`):
  keys that do not exist, have no read right for the account, or have no
  representable entry right now — valueless entries land in `items` with
  their `availability` reason, **not** in `unknown_keys`, and entries
  hidden by the `readonly`/`availability` filters likewise do not.
- `/values` is the compact polling form of `/devices/{sn}/settings` (same
  entries, same order: numeric keys first, then alphanumeric). Only `/devices`
  and `/settings` paginate (opaque `cursor`, `limit` 1–200 default 50,
  `next_cursor: null` = last page; bad `limit`/`cursor` → 400).
- Responses are always `application/json; charset=utf-8`; paths end without
  slash (trailing slash → 404); only `GET`/`HEAD` are answered.

## Known portal quirks / open vendor questions

- `/values` items once contained **duplicate keys** (`error_1` twice, same
  value); the parser tolerates it — reported to vendor, latest capture
  serves it once (spec meanwhile legitimized duplicate `key` entries for
  per-software-level variants, discriminated by `availability`).
- Settings `816`/`817`/`818` (SG Ready cooling ΔT) were "no longer served"
  until the 2026-10-31 spec delivery; they appear in `/values` as valueless
  entries with `availability: "version"` (regulator software too old) and
  null value — vendor item resolved by the spec delivery, field renamed to
  `availability` in the 2026-12-15 revision.
- `tk2` ([TK2] Kreis 2 Temperatur) was served `supported: true` with `value:
  null` (while v1 leaked the raw -989/-98.9 °C "no sensor" sentinel); the
  user ruled the null wrong and asked the vendor — resolved by the
  2026-12-15 spec revision: the `supported`/`unsupported_reason` pair was
  replaced by the single `availability` enum, and the contract "`value` is
  `null` exactly when `availability` != `available`" closes the ambiguous
  state; the spec's own example qualifies tk2 as `availability: "missing"`
  ("device reports a temperature sensor as not available, e.g. not
  attached"). Expect the live portal to flip tk2 to a valueless entry at
  the next capture; test drift pins DERIVE this from the fixture, so no
  test edits are needed.
- The device→portal **reporting cadence** is unspecified in the docs — only
  the 20 s response cache is guaranteed. Needed before shipping any
  `observed_at` staleness heuristic.
- The API serves **no device name, owner, or contact data** — human labels
  must come from `device_type`/serial/user input, never the portal.

## Deferred API v2 work (candidate next phases)

- Device registry enrichment: `model`/`sw_version` from `/devices`
  (`device_type`, `firmware_version`; nullable everywhere).
- Error entities from `/devices/{sn}/errors`: `issues[]` = one group per
  controller error code (`code`, `text`, `first_seen`, `last_seen`, `count`,
  `status`), most recent first; a group is current while re-reported within
  the portal's **14-day** window, then a reappearance starts a new group.
  Input for a device-state binary sensor.
- `observed_at` staleness → repair issue (gated on the vendor answer above;
  `observed_at` = oldest of several sources, `null` = no data; `is_online`
  exists only on `/devices`, **not** on the polled `/values` — offline
  devices keep serving their last cached reading).
- Multi-device "one entry, N devices" model — see DECISIONS D18.
- `keys=` filter on `/values` (+ `unknown_keys` as a per-device drift signal
  complementing `scripts/check-register-drift.py`; keys hidden by the
  `readonly` filter do **not** land in `unknown_keys`).
- Binding-rot probe: `GET /settings/{key}` answers **200 with
  `{"items": []}`** for unknown keys (never 404) — distinguishes
  device-variant-missing from portal-wide removal (needs `settings:read`).
- Options-flow poll-interval knob (20…300 s; 61 s kept for now).
- Quota diagnostics surface (`X-RateLimit-*` headers are debug-log only).


## Snapshot testing

Several tests are based on snapshots in which the expected test results are stored. If the test results change, the corresponding tests will fail. In this case, the snapshots need to be updated again.
To update a snapshot, run the test with the `--snapshot-update` flag, e.g.
```
pytest tests/test_sensor.py --snapshot-update
```
When the test is run again (without the update flag), it compares the results to the stored snapshot, and all checks should pass.

**Warning:** Before updating the snapshot, make sure the code is working correctly - otherwise, you might end up saving incorrect results!
