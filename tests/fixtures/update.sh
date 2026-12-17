#!/bin/bash

test -f ../../.env && source ../../.env

if [ -z "$API_KEY" -o -z "$SERIAL_NO" ]; then
	echo "API_KEY / SERIAL_NO undefined."
	exit 1
fi

curl -H "Authorization: Bearer $API_KEY" https://fernportal.xtherma.de/api/device/$SERIAL_NO > temp.json

# anonymize and inject values so our snapshots don't change needlessly.
# the main goal here is to pick up changes in the REST API.
cat temp.json | \
jq  '.serial_number = "FP-04-123456"' | \
jq '(.settings[] | select(.key == "310" and .value != null)).value = 1' | \
jq '(.settings[] | select(.key == "311" and .value != null)).value = -9' | \
jq '(.settings[] | select(.key == "312" and .value != null)).value = 14' | \
jq '(.settings[] | select(.key == "316" and .value != null)).value = 22' | \
jq '(.settings[] | select(.key == "320" and .value != null)).value = 29' | \
jq '(.settings[] | select(.key == "350" and .value != null)).value = 0' | \
jq '(.settings[] | select(.key == "351" and .value != null)).value = 28' | \
jq '(.settings[] | select(.key == "352" and .value != null)).value = 35' | \
jq '(.settings[] | select(.key == "355" and .value != null)).value = 25' | \
jq '(.settings[] | select(.key == "356" and .value != null)).value = 20' | \
jq '(.settings[] | select(.key == "360" and .value != null)).value = 20' | \
jq '(.settings[] | select(.key == "410" and .value != null)).value = 0' | \
jq '(.settings[] | select(.key == "411" and .value != null)).value = -9' | \
jq '(.settings[] | select(.key == "415" and .value != null)).value = 35' | \
jq '(.settings[] | select(.key == "416" and .value != null)).value = 25' | \
jq '(.settings[] | select(.key == "420" and .value != null)).value = 35' | \
jq '(.settings[] | select(.key == "450" and .value != null)).value = 1' | \
jq '(.settings[] | select(.key == "451" and .value != null)).value = 33' | \
jq '(.settings[] | select(.key == "452" and .value != null)).value = 33' | \
jq '(.settings[] | select(.key == "455" and .value != null)).value = 29' | \
jq '(.settings[] | select(.key == "456" and .value != null)).value = 20' | \
jq '(.settings[] | select(.key == "460" and .value != null)).value = 20' | \
jq '(.settings[] | select(.key == "501" and .value != null)).value = 50' | \
jq '(.settings[] | select(.key == "522" and .value != null)).value = 45' | \
jq '(.settings[] | select(.key == "811" and .value != null)).value = 5' | \
jq '(.settings[] | select(.key == "812" and .value != null)).value = 10' | \
jq '(.settings[] | select(.key == "813" and .value != null)).value = 0' | \
jq '(.settings[] | select(.key == "412" and .value != null)).value = 18' | \
jq '(.settings[] | select(.key == "315" and .value != null)).value = 32' | \
jq '(.settings[] | select(.key == "002" and .value != null)).value = 4' | \
jq '(.settings[] | select(.key == "001" and .value != null)).value = 1' | \
jq '(.settings[] | select(.key == "003" and .value != null)).value = 0' | \
jq '(.settings[] | select(.key == "808" and .value != null)).value = 0' | \
jq '(.settings[] | select(.key == "815" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "tvl" and .value != null)).value = 261' | \
jq '(.telemetry[] | select(.key == "trl" and .value != null)).value = 267' | \
jq '(.telemetry[] | select(.key == "tw" and .value != null)).value = 515' | \
jq '(.telemetry[] | select(.key == "tk" and .value != null)).value = 325' | \
jq '(.telemetry[] | select(.key == "tk1" and .value != null)).value = 301' | \
jq '(.telemetry[] | select(.key == "tk2" and .value != null)).value = -989' | \
jq '(.telemetry[] | select(.key == "vf" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "ta" and .value != null)).value = 135' | \
jq '(.telemetry[] | select(.key == "ta1" and .value != null)).value = 120' | \
jq '(.telemetry[] | select(.key == "ta4" and .value != null)).value = 121' | \
jq '(.telemetry[] | select(.key == "ta24" and .value != null)).value = 118' | \
jq '(.telemetry[] | select(.key == "ld1" and .value != null)).value = 5' | \
jq '(.telemetry[] | select(.key == "ld2" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "tr" and .value != null)).value = 219' | \
jq '(.telemetry[] | select(.key == "evu" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "pkl" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "pk" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "pk1" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "pk2" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "pww" and .value != null)).value = 1' | \
jq '(.telemetry[] | select(.key == "hw_target" and .value != null)).value = 50' | \
jq '(.telemetry[] | select(.key == "h_target" and .value != null)).value = 229' | \
jq '(.telemetry[] | select(.key == "h1_target" and .value != null)).value = 229' | \
jq '(.telemetry[] | select(.key == "h2_target" and .value != null)).value = 350' | \
jq '(.telemetry[] | select(.key == "c_target" and .value != null)).value = 200' | \
jq '(.telemetry[] | select(.key == "c1_target" and .value != null)).value = 200' | \
jq '(.telemetry[] | select(.key == "c2_target" and .value != null)).value = 200' | \
jq '(.telemetry[] | select(.key == "in_hp" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "v" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "out_hp" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "efficiency_hp" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "efficiency_total" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "in_backup" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "out_backup" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "ta8" and .value != null)).value = 109' | \
jq '(.telemetry[] | select(.key == "sg" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_hp_out_h" and .value != null)).value = 1428' | \
jq '(.telemetry[] | select(.key == "day_hp_out_c" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_hp_out_hw" and .value != null)).value = 398' | \
jq '(.telemetry[] | select(.key == "day_backup3_out_h" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup6_out_h" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup6_out_hw" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup3_out_hw" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_hp_in_h" and .value != null)).value = 244' | \
jq '(.telemetry[] | select(.key == "day_hp_in_c" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_hp_in_hw" and .value != null)).value = 119' | \
jq '(.telemetry[] | select(.key == "day_backup3_in_hw" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup6_in_hw" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup3_in_h" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "day_backup6_in_h" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "14a" and .value != null)).value = 0' | \
jq '(.telemetry[] | select(.key == "controller_v" and .value != null)).value = 243' | \
jq '(.telemetry[] | select(.key == "error" and .value != null)).value = 1' | \
jq '(.telemetry[] | select(.key == "mode" and .value != null)).value = 3' | \
cat - > rest_response.json
