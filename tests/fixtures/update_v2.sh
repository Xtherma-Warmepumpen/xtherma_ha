#!/bin/bash
# Refresh the REST API v2 fixture (tests/fixtures/rest_v2_response.json).
#
# Mirrors update.sh for the v2 transport: fetches the live response of
# GET /api/v2/devices/{sn}/values and stores it 1:1 — the structural
# baseline for detecting changes in the REST API surface (key set, units).
# Only stability pins are injected:
#
#   - .items[].value   pinned from the PINS table below (wall-clock drift
#                      would otherwise churn the snapshots); keys not in
#                      PINS keep their live value, which then re-pins
#                      stably on the next refresh.
#   - .items[].observed_at / .pending  pinned (wall clock / actuator state;
#                      the client only debug-logs them, pin kept so
#                      snapshots stay byte-identical if ever surfaced).
#
# Everything else (items order, key set, unit, unknown_keys) is passed
# through exactly as the server delivers it.
#
# PINS carries the stable synthetic device state also pinned by update.sh,
# in display units. Keep the two lists in lockstep: when you change a pin
# there, change the matching display value here
# (tests/test_client_rest_v2.py asserts the two fixtures parse
# value-identical). NULL_KEYS forces the guard entries to stay null
# (per-entry-skip test guards). in_total is NOT pinned: v1's null was a
# portal bug, v2 meters a real 0.0 kW at idle — server value wins.
#
# Env (via ../../.env): API_KEY_V2 (xth_<key_id>_<secret>, needs the
# devices:read scope) and SERIAL_NO. API_KEY (v1) is not needed here.

test -f ../../.env && source ../../.env

if [ -z "$API_KEY_V2" -o -z "$SERIAL_NO" ]; then
	echo "API_KEY_V2 / SERIAL_NO undefined."
	exit 1
fi

if ! echo "$API_KEY_V2" | grep -Eq '^xth_[a-z0-9]{12}_.+$'; then
	echo "API_KEY_V2 does not match the v2 key pattern ^xth_<12 lower alnum>_<secret>\$."
	exit 1
fi

NULL_KEYS='["h1_active_curve","h2_active_curve","sentinel_null"]'

curl -fsS -H "Authorization: Bearer $API_KEY_V2" \
	"https://fernportal.xtherma.de/api/v2/devices/$SERIAL_NO/values" > temp_v2.json || {
	echo "GET /api/v2/devices/\$SERIAL_NO/values failed (scope 403? key expired? serial wrong?)."
	exit 1
}

read -r -d '' PINS <<'EOF' || true
{
	"tvl": 26.1,
	"trl": 26.7,
	"tw": 51.5,
	"tk": 32.5,
	"tk1": 30.1,
	"tk2": -98.9,
	"vf": 0,
	"ta": 13.5,
	"ta1": 12.0,
	"ta4": 12.1,
	"ta24": 11.8,
	"ld1": 5,
	"ld2": 0,
	"tr": 21.9,
	"evu": 0,
	"pkl": 0.0,
	"pk": 0,
	"pk1": 0,
	"pk2": 0,
	"pww": 1,
	"hw_target": 50,
	"h_target": 22.9,
	"h1_target": 22.9,
	"h2_target": 35.0,
	"c_target": 20.0,
	"c1_target": 20.0,
	"c2_target": 20.0,
	"in_hp": 0,
	"v": 0.0,
	"out_hp": 0,
	"efficiency_hp": 0.0,
	"efficiency_total": 0.0,
	"in_backup": 0,
	"out_backup": 0,
	"ta8": 10.9,
	"sg": 0,
	"day_hp_out_h": 14.28,
	"day_hp_out_c": 0.0,
	"day_hp_out_hw": 3.98,
	"day_backup3_out_h": 0.0,
	"day_backup6_out_h": 0.0,
	"day_backup6_out_hw": 0.0,
	"day_backup3_out_hw": 0.0,
	"day_hp_in_h": 2.44,
	"day_hp_in_c": 0.0,
	"day_hp_in_hw": 1.19,
	"day_backup3_in_hw": 0.0,
	"day_backup6_in_hw": 0.0,
	"day_backup3_in_h": 0.0,
	"day_backup6_in_h": 0.0,
	"14a": 0,
	"controller_v": 2.43,
	"error_2": 1,
	"mode": 3,
	"error_1": 0,
	"in_hp_kw": 0,
	"out_hp_kw": 0,
	"310": 1,
	"311": -9,
	"312": 14,
	"316": 22,
	"320": 29,
	"350": 0,
	"351": 28,
	"352": 35,
	"355": 25,
	"356": 20,
	"360": 20,
	"410": 0,
	"411": -9,
	"415": 35,
	"416": 25,
	"420": 35,
	"450": 1,
	"451": 33,
	"452": 33,
	"455": 29,
	"456": 20,
	"460": 20,
	"501": 50,
	"522": 45,
	"811": 5,
	"812": 10,
	"813": 0,
	"412": 18,
	"315": 32,
	"002": 4,
	"001": 1,
	"003": 0,
	"hw_now": 0,
	"816": 0,
	"817": 0,
	"818": 0,
	"815": 0,
	"sentinel_string": "-9.5",
	"sentinel_bool": true
}
EOF

# anonymize and inject values so our snapshots don't change needlessly.
# the main goal here is to pick up changes in the REST API (key set, units).
# nulls are never pinned over: null is meaningful ("no data").
# valueless entries are never touched at all: under every wire shape the
# spec mandates value/label/observed_at null and pending false there —
# pinning into them would fabricate a spec-violating fixture; a violation
# is vendor feedback, not something to paper over here. Valueless is
# derived shape-agnostically: value null, or (availability shape) a
# presence-but-not-"available" availability field.
jq --argjson pins "$PINS" --argjson nulls "$NULL_KEYS" '
	.items |= map(
		.key as $k
		| if (.value == null)
		      or ((.availability // "available") != "available") then .
		  else
		    .observed_at = (if .observed_at == null then null else 1761800000000 end)
		    | .pending = false
		    | .value = (if ($nulls | index($k)) then null
		      elif ($pins | has($k)) and (.value != null) then $pins[$k]
		      else .value end)
		  end
	)' temp_v2.json > temp_v2_pinned.json || { echo "pinning failed."; exit 1; }

cp temp_v2_pinned.json rest_v2_response.json
rm -f temp_v2_pinned.json
