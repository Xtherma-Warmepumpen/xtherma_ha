# Plan: Incorporate Updated `OPEN-API-V2.json`

Status: **RECONCILED against the 2026-12-15 spec revision (see addendum at the end)** — parser/tests/tooling/docs consumed `supported`/`unsupported_reason` per P1–P4 (2026-10-31/11-04), then re-reconciled to the `availability` field (2026-12-15). Working tree uncommitted, branch `api_v2_clean`.

## 1. What actually changed (structural diff vs `HEAD`)

No new endpoints, no removed schemas, error table / auth / quota / pagination / headers all identical. The delta is a **values-contract extension**:

| Change | Detail |
|---|---|
| New required fields on every entry | `supported: bool` + `unsupported_reason: "unknown"\|"hardware"\|"version"\|"inactive"\|null` — added to all 8 type schemas (`NumberSetting`…`TimerSetting`) **and `ValueItem`** (our `/values` poll shape) |
| Unsupported-entry semantics | `supported: false` ⇒ `value`, `label`, `observed_at` are `null`, `pending` always `false`; `name`/`type`/`unit`/`min`/`max`/`options`/`readonly` still populated |
| Duplicate `key` entries are now spec'd | One `key` can have several entries (e.g. one per controller software level); the device returns **all** of them, `supported` tells which one applies |
| New query filter | `supported=true\|false` on `/devices/{sn}/settings` and `/devices/{sn}/values` (case-insensitive; other values → 400 `validation_error`) |
| `unknown_keys` narrowed | Now only "key doesn't exist / no read right / no representable entry right now"; device-unsupported keys live in `items` with `supported: false`, **not** in `unknown_keys` |
| ~~`servers[0].url`~~ | RESOLVED 2026-10-31: no change — `servers[0].url` is `https://fernportal.xtherma.de` in the working tree and at HEAD (verified 0 occurrences of any dev host). The earlier `dev.xtherma.de` claim came from a stale dated export that was overwritten in the merge; nothing to rule on, `FERNPORTAL_URL_V2` (`custom_components/xtherma_fp/const.py:26`) untouched and correct. |

## 2. Impact assessment

- **Nothing breaks today.** The forward-compat contract (additive-only, ignore unknown fields) is exactly what we implemented: the parser (`custom_components/xtherma_fp/xtherma_client_rest_v2.py:213-255`) ignores unknown fields, and `supported: false` entries are *already* skipped by the null-value skip at `xtherma_client_rest_v2.py:233-236`. The current 1:1 fixture (`tests/fixtures/rest_v2_response.json`, 92 items, no nulls) is unaffected.
- **This is the deferred item landing.** The tk2-thread DEFERRED ruling ("read_value WARNING demotion / skipped-null tracking — WAITING for new portal keys covering *value not supported* cases") was waiting for precisely this vendor delivery. Incorporating it means consuming `supported`/`unsupported_reason` to finally distinguish **"device doesn't support this"** (silent, debug, expected) from **"supported but no data"** (the tk2 anomaly).
- Duplicate-key safety today is *accidental* (last-write-wins dict + null-value skip protects it) and unpinned by any test.
- No code in the repo parses the spec file; only `NOTES.md` / `ARCHITECTURE.md` reference it as a source doc.

## 3. Work plan

### P0 — Spec intake (commit only)

- Commit the updated `OPEN-API-V2.json` (needs user authorization, AGENTS rule 2), after ruling on the `servers.url` question (keep as-is vs. correct to fernportal in our vendored copy).

### P1 — Parser consumes the fields (root fix, one commit)

- `const.py`: add wire-key constants `KEY_SUPPORTED`, `KEY_UNSUPPORTED_REASON`.
- `_parse_values` (`xtherma_client_rest_v2.py`):
  - `supported is False` → skip with debug log incl. reason (new distinct log line).
  - `supported is True` + `value: null` → remains the "no data" path (this is where the demotion/logging refinement lands).
  - **Tolerant default: missing `supported` field ⇒ treat as supported** — keeps the pre-change fixture and all 457 snapshots byte-identical, which doubles as the regression pin.
  - Unknown `unsupported_reason` string → treat as unsupported, log raw (closed-enum but additive-only vendor rule).

### P2 — Tests

New cases in `tests/test_client_rest_v2.py`:

- `supported:false` skip (debug, not warning).
- `supported:true` + null value = no-data path.
- Missing-field tolerance (old wire shape parses unchanged).
- **Duplicate `key` (supported + unsupported) in both orderings → value never clobbered** (pins the currently-accidental behavior).
- Garbage / non-bool `supported` value defended.

The dual-fixture parity test (v1 post-factor == v2) must stay green unchanged — the gate.

### P3 — Fixture / tooling policy

- `tests/fixtures/rest_v2_response.json` stays a 1:1 live capture — no hand-injected fields (standing ruling). It gains `supported`/`unsupported_reason` naturally on the next `update_v2.sh` live run.
- `tests/fixtures/update_v2.sh`: guard pins against unsupported entries — PINS/NULL_KEYS must never write `.value` into a `supported:false` item (spec mandates null there); apply the same `supported`-aware condition introduced with the tk2 pin fix.
- `scripts/check-register-drift.py`: decide whether unsupported (null-valued) items count as "served" for key-set drift — recommendation: count key presence but report `supported:false` rows separately.

### P4 — Docs

- `ARCHITECTURE.md` (v2 transport paragraph, :44) — extend the wire-contract sentence: supported/unsupported_reason policy, duplicate-key discrimination, narrowed `unknown_keys` semantics.
- `DECISIONS.md` — new entry: unsupported entries excluded from the key/value map, missing-field tolerance, duplicate-key policy.
- `NOTES.md` — update wire conventions + the 4 `unsupported_reason` values; drop the vendor note once confirmed delivered.

### P5 — Fold into the `pending` task (still unauthorized)

- Spec pins: `pending` is always `false` when `supported:false` ⇒ the `_pending_keys` / `is_pending` design only applies to supported entries.
- **Reconcile:** `docs/pending-values.md` is recorded as written in CONTEXT but **does not exist in the tree** — needs recovery or rewrite before that task executes.

## 4. Explicitly *not* doing

- No `?supported=true` server filter on the poll — keep the fetch-all posture (H-D6); unsupported entries are the free "what appears after firmware updates" visibility.
- No changes to `FERNPORTAL_URL_V2`, the error taxonomy, the coordinator, or the v1 client.

## 5. Gates

Each step: `scripts/lint` + `python -m pytest --timeout=10`. Snapshot byte-identity is the drift pin (P1–P2 are behavior-neutral against the current fixture).

## 6. Decisions needed from user

1. ~~`dev.xtherma.de` servers-url provenance~~ — RESOLVED: no such value in the spec (see §1); nothing to rule on.
2. Authorization to commit the spec (P0) and start P1. *(P1–P4 executed 2026-10-31, uncommitted; see CONTEXT.md Operational State.)*

## Addendum — 2026-12-15 spec revision: `supported`/`unsupported_reason` → `availability`

The user reported that `OPEN-API-V2.json` was updated again: "improve handling of values with a `null` value. A null value should now always properly qualified." Reconciled against the working-tree spec:

- The 2026-10-31/11-04 field pair **`supported: bool` + `unsupported_reason`** is **replaced by a single `availability` enum** on every entry (all 8 type schemas + `ValueItem`): `available` | `unknown` | `hardware` | `version` | `inactive` | `missing` | `no_data` — still an **open enum** (spec Grundregeln: extensions are additive-only; unknown values handled like any valueless entry).
- The null-value contract is now closed: **`value` is `null` exactly when `availability` != `available`** (and then `label`/`observed_at` are `null`, `pending` `false`, metadata still populated). The ambiguous "supported:true + value:null" state (the tk2 anomaly) is gone — canonicalized as `availability: "missing"` (the spec's own `/settings` example uses tk2) or `"no_data"`.
- Duplicate `key` entries (one per controller software level) are discriminated by `availability`; the query filter moved from `supported=true|false` to `availability=<enum>` on `/devices/{sn}/settings` + `/values`.
- `unknown_keys` narrowing is unchanged in spirit: valueless entries live in `items` with their `availability` reason, not in `unknown_keys`.

**Reconciliation executed** (behavior-neutral against the current supported-shape fixture — gates green, 457 snapshots byte-identical):

- `const.py`: `KEY_SUPPORTED`/`KEY_UNSUPPORTED_REASON` → `KEY_AVAILABILITY`.
- `xtherma_client_rest_v2.py::_parse_values`: skip condition is now `availability` present and != `"available"` (string reason → debug log incl. raw value; non-string → warn-and-skip, contract-violation defense kept); missing `availability` field → tolerant default = available (pre-change wire shape still parses); skip-before-value-read retained (duplicate-key ordering-safe).
- Tests: derived predicates (`_V2_UNSERVED_KEYS`, `unserved_ids`) are now **shape-agnostic** (`value is None` OR availability present and != available), so the current supported-shape fixture and the next availability-shape re-record both pass with zero test edits; reason-parametrize widened to the 6-value enum; dup-key + missing-field + non-string defenses retained.
- `update_v2.sh`: valueless-entry guard is now shape-agnostic (`.value == null` OR `.availability // "available" != "available"`); PINS table unchanged.
- `check-register-drift.py`: `_unsupported_only` → `_valueless_only`, keyed on `value is None` (the one discriminator common to v1 + both v2 shapes); report vocabulary updated.
- Docs: ARCHITECTURE wire-contract sentence, DECISIONS **D19**, NOTES wire conventions + quirks rewritten for `availability`.

**Not changed:** fetch-all posture (no `?availability=available` filter — H-D6), `FERNPORTAL_URL_V2`, error taxonomy, coordinator, v1 client, the 1:1 fixture (regeneration remains a user `update_v2.sh` live action; the shape-agnostic predicates absorb the field flip with no test edits).
