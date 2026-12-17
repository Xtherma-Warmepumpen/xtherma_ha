<h2 align="center">
   <a href="https://www.xtherma.de/">Xtherma</a> Heatpump integration for <a href="https://www.home-assistant.io">Home Assistant</a>
   </br></br>
</h2>

Home Assistant integration for Xtherma heatpumps. It supports two interchangeable
connection types, selected per config entry:

| | Fernportal REST API | Modbus/TCP |
|---|---|---|
| Path | cloud (`fernportal.xtherma.de`) | local network |
| Access | read-only | read + write |
| Polling | 1 min (server rate limit) | 30 s |
| Entities | ~88 | ~92 |

New REST entries always use the **Fernportal API v2** (API key + device
picker). The legacy v1 token API is deprecated by the vendor (sunset
announced) and remains available only to reconfigure entries that are still
on v1 — see [Fernportal API v2](#fernportal-api-v2-rest).

| | Fernportal API v2 | Fernportal API v1 (legacy) |
|---|---|---|
| Credentials | API key (`xth_…`) | legacy API token |
| Serial number | picked from your device list | typed manually |
| Quota | 50 requests/min per account | 1500 requests/24 h + 6 s spacing |
| Status | current | deprecated, vendor-announced sunset |

The two credential types are **not interchangeable** — a v1 token never works
on v2 and vice versa. The portal issues **no new v1 tokens** and revokes
tokens idle for 12 months, so a working v1 entry is worth keeping: upgrade it
to v2 via **Configure** instead of deleting and re-adding.

## Features

- **Sensors** — temperatures (flow/return/hot water/tank), heating power,
  power consumption, energy counters, and more.
- **Binary sensors** — pumps, system faults, EVU and §14a EnWG lock states.
- **Switches / numbers / selects** (writable via Modbus/TCP) — operating mode,
  setpoints, heating/cooling curves, SG-ready settings, and more. When paired
  over the REST API these entities exist but are read-only; attempting to
  change them reports a "read-only" error instead of writing.
- Automatic device registry entry, reconfigure flow, and English/German UI.

## Requirements

- Home Assistant `2026.9.0` or newer (the core **Modbus** integration is used
  as the Modbus/TCP transport and is loaded automatically).
- For the REST variant: a Fernportal account and an **API key** created in the
  portal (Profil → API-Zugänge); see [Fernportal API v2](#fernportal-api-v2-rest).
- For the Modbus/TCP variant: the heatpump reachable via Modbus/TCP on your
  LAN (host, port, slave address).

## Installation (HACS)

1. Go to your Home Assistant > HACS management page.
2. Open the three-dot menu and select `Custom repositories`.
3. In the repository field, add `https://github.com/Xtherma-Warmepumpen/xtherma_ha` and select type `Integration`.
4. Click `Add`.

After that, you can search and download the Xtherma integration. Once downloaded within HACS, you will be able to add it via Home Assistant's **Settings > Devices & Services > Add Integration**.

## Installation (manual)

Copy the folder `custom_components/xtherma_fp` into the HA installation so that it can be found under `/config/custom_components/xtherma_fp`.
Then restart Home Assistant.

## Configuration

In **Settings > Devices & Services**, click on **Add Integration** and search for **Xtherma**. The flow asks for:

1. **Name** of the entry and the **connection type** — pick one:
   - **Fernportal REST API (cloud)**: paste your **API key**, then pick the
     heatpump from the device list the portal reports for your account. No
     serial number to type — it is taken from the selection.
   - **Modbus/TCP (local)**: **serial number** (format `FP-XX-XXXXXX`),
     **IP address** (default port `502`, slave address `1`).

The settings are validated against the device (or the portal, for REST)
before the entry is created. Use **Configure** on the finished entry to
switch connection type, re-pick the device, or rotate the API key
(reconfigure flow). If a portal key expires or is revoked, the integration
asks for a fresh key via the **reauth** flow.

### Options

- **Detect empty data on Modbus/TCP** (on by default): ignores empty readings
  from the Modbus/TCP server to avoid jumps in sensor history.

## Fernportal API v2 (REST)

### Creating the API key

1. Log in at `fernportal.xtherma.de` and open **Profil → API-Zugänge**.
2. Create an access with the **`devices:read`** scope — that is all this
   integration needs (`settings:read` is *not* required).
3. Copy the key (format `xth_…`) into the config flow. It is shown only once.

**Two-factor authentication:** the API itself never asks for a second factor,
but creating the first API access flags an account-wide 2FA duty with a
fixed deadline (*Stichtag*). From that date on, every request of every key
fails with `twofa_required` until the account has a second factor
(authenticator app or passkey). Keys stay valid and work again immediately
after enabling 2FA — enable it right at first key creation to avoid the
outage. Until then, an account with 2FA already enabled is unaffected.

**Quota:** each v2 entry polls once per minute (≈ 1 request/min). The budget
is **50 requests/min per portal account** in a sliding window, shared by all
entries and any other tooling using the same account — up to ~15 v2 entries
per account are comfortable. Exceeding it delays updates (the integration
backs off per the server's `Retry-After`), it does not lose data. Polling
faster than **20 s** per device is pointless: the portal caches device data
server-side for 20 s.

**Rotation & reauth:** keys expire after a selectable lifetime (default
1 year, "never expires" available; the profile warns 30 days ahead). Up to
**20 credentials** (active + grace) can exist per account; the portal
suggests one key per integration. In the portal, **Rotieren** issues a
replacement key (same name, scopes, device selection, IP allowlist) and keeps
the old one valid for a **24 h grace period** — enough time to paste the new
key into the integration. If the old key expires or is revoked meanwhile, the entities go
unavailable and the entry shows a **reauth** request: open it, paste the new
key, done — entry, device and entity history are preserved. The integration
stops polling on dead keys so failed attempts can never lock your HA host
out (the portal locks an IP/key after 10 failed attempts within 15 min).

### Troubleshooting REST v2

- **Device shows `unavailable`, message "device blocked"** — the data is
  blocked in the portal: missing/expired data-protection consent or active
  privacy mode on the device. Fix it in the portal; the integration recovers
  on its own (no reauth needed).
- **A repair issue appears** (`2FA required`, `IP not allowed`, or `API
  access disabled`) — the portal refuses your key durably and the fix lives
  in the portal: enable 2FA, add the HA host's IP to the key's allowlist, or
  re-enable API access for the account. The issue clears itself once a poll
  succeeds again.
- **"insufficient scope"** — the key was created without `devices:read`;
  recreate it with that scope and paste it via reauth/reconfigure.
- **Key rejected as expired/revoked** — use **Rotieren** in the portal and
  reauth with the new key.

## Troubleshooting & Logging

The most common setup errors are reported directly in the config flow
(e.g. wrong API token, Fernportal rate limit, unreachable Modbus server).

Debug logs can be enabled as follows:

```yaml
logger:
  default: info
  logs:
    custom_components.xtherma_fp: debug
```

## Good to know

- **REST API**: the integration polls once per minute per entry, well within
  the Fernportal quota (v2: 50 requests/min per account; legacy v1: 1500
  requests/24 h with 6 s spacing). If you just set up the integration, expect
  the first values to appear within a minute.
- **Modbus/TCP**: values are refreshed every 30 seconds. After changing a
  setting, the integration briefly blocks re-reads so that fresh writes are
  not overwritten by stale device data.
- Write access (switches, numbers, selects) requires the Modbus/TCP
  connection; over REST these entities are display-only.
- Some registers are read-only on the device itself, independent of
  connection type; attempts to change them are rejected with an error.

## License

Apache License 2.0 — see [LICENSE](LICENSE).

Issues: <https://github.com/Xtherma-Warmepumpen/xtherma_ha/issues>
