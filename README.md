<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/crocowatt/brand/dark_logo.png">
  <img src="custom_components/crocowatt/brand/logo.png" width="230" alt="Crocowatt">
</picture>

# Crocowatt for Home Assistant

Monitor a Crocowatt EMS over the local network. The integration opens one read-only WebSocket per EMS, discovers the configured devices and receives complete snapshots. It sends no device commands, polls no endpoints and imports no historical data.

## Installation

Use Home Assistant Core 2026.9 or newer and a Crocowatt app build that supports `GET /api/stream`. The stream needs no database migration.

Version 0.2.0 adds battery capacity, charging mode, EV name and events. These features require a Crocowatt app build that sends the new fields. Earlier versions of the stream still supply their existing sensors.

### Install with HACS

[Open Crocowatt in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=crocowatt&repository=ha-crocowatt&category=integration) and add the repository when prompted. To add it manually, open **HACS → ⋮ → Custom repositories**, paste `https://github.com/crocowatt/ha-crocowatt`, choose **Integration** and select **Add**.

Open **Crocowatt** in HACS and select **Download**. Choose `main` if prompted for a version. Restart Home Assistant if HACS requests it.

### Manual installation

Copy the entire `custom_components/crocowatt` folder from this repository into the `custom_components` folder beside your `configuration.yaml`. Restart Home Assistant.

### Connect to the EMS

1. In Crocowatt, open **Configuration → API → Tokens** as an administrator. Create a **viewer** API token for Home Assistant and copy it when shown.
2. In Home Assistant, open **Settings → Devices & services → Add integration** and select **Crocowatt**.
3. Enter the local EMS URL, including its scheme and port if needed, and paste the token. For example, an EMS listening directly on port 8080 could use `http://192.168.1.25:8080`. Use HTTPS with a trusted certificate where available. [Plain HTTP and WebSocket traffic is unencrypted](https://www.rfc-editor.org/rfc/rfc6455.html#section-10.6), including the token.

The integration checks the first snapshot and uses the existing Crocowatt device ID. If the platform supplies no ID, Home Assistant uses its own config entry ID to keep the entities stable. In that case it can detect duplicate URLs but cannot tell if a different EMS takes over the same address. After setup a single connection serves all entities. If the address changes, use **Reconfigure**. If the token is revoked, Home Assistant prompts for a replacement.

## Energy dashboard

Select the following sources in [Energy settings](https://www.home-assistant.io/docs/energy/). Leave Recorder enabled for the selected sensors. The integration leaves existing dashboard settings untouched.

| Source | Device | Select these kWh sensors | Optional power sensor |
|---|---|---|---|
| Grid | Grid meter | Grid import and Grid export | Grid power |
| Solar panels | Each PV inverter | Solar production | Solar power |
| Home battery | Each battery system | Energy charged and Energy discharged | Battery power |
| Individual device | Smart load or submeter | Energy consumption | Power |
| Individual device | EV charger | Energy delivered | Power |

**Use the individual counters for the Energy dashboard.** This lets Home Assistant recognize a reset on each meter separately. The EMS also shows combined solar and battery readings. Adding or removing a device changes those sums immediately, which can create a false spike in energy statistics. Selecting both the individual counters and the combined readings counts energy twice.

Grid import and battery discharge are positive. Export and charging are negative. The EMS total consumption includes smart loads and chargers.

### How to read the sensors

- The EMS normally sends a snapshot every second. Each device has its own measurement cadence. Missing or stale readings become unavailable. A missing measurement never becomes a zero.
- The EMS forwards each hardware counter in kWh. A meter reset appears directly in that reading. Home Assistant uses [`total_increasing`](https://contributors.home-assistant.io/core/entities/sensor/#long-term-statistics) to handle resets and calculate energy use.
- Combined solar and battery counters sum the current meters. With two inverters reading 300 and 8,000 kWh, the EMS shows 8,300 kWh.
- HA Recorder builds statistics from the first observed value. If the meter keeps counting during a disconnect, HA can record the increase when the stream resumes. It cannot reconstruct the timing or recover readings lost to a meter reset during the outage.
- The integration exposes the measurements available from each device. Power-only devices have no estimated kWh sensor. A missing energy register on one inverter prevents a misleading partial site total.
- Hybrid systems report separate solar and battery devices. Battery packs that share a single measurement channel appear as one battery system. Multiple batteries need known capacities for a weighted state of charge. A composite smart load exposes its physical members once.
- **Battery capacity** shows the full capacity in kWh reported by each battery system. When the driver supplies no valid capacity, Crocowatt uses the capacity configured on the inverter. The EMS shows the sum only when every battery is online and its capacity is known. State of charge is a separate percentage.
- **Charging mode** follows the active session in Crocowatt. The options are Off (`off`), Solar (`sun`), Eco (`eco`), Turbo (`turbo`) and Goal (`goal`). **EV name** shows the vehicle selected for that session. It stays unavailable until a vehicle is selected. Both sensors become unavailable when the managed session ends or the vehicle is unplugged.

## Events and automations

The **Event** entity on the EMS shows the latest notification. Each new notification also fires a `crocowatt_event` on the Home Assistant event bus, even when the sensor values stay the same. Events use the existing WebSocket. Events missed during a disconnect are never replayed.

For example, this automation creates a notification when a vehicle is plugged in.

```yaml
alias: Crocowatt EV connected
triggers:
  - trigger: event
    event_type: crocowatt_event
    event_data:
      event_type: charger_plugged_in
actions:
  - action: persistent_notification.create
    data:
      title: EV connected
      message: "{{ trigger.event.data.event_data.get('asset_name', 'Charger') }} is connected."
```

Other useful event types include `asset_offline`, `asset_fault_detected` and `charging_session_target_at_risk`. To inspect them, listen for `crocowatt_event` in **Developer tools → Events**. Each event includes the Home Assistant `config_entry_id` and `device_id`, Crocowatt `event_id` and `asset_id`, Unix time in seconds (`ts_utc_s`), `event_type`, `category`, `severity` and an `event_data` object. The latter can include device, vehicle and session details. Account details, token names and local paths are excluded.

## Development

The integration has been tested with Home Assistant Core 2026.9.0 and 2026.10.4 on Python 3.14. The tests use local WebSocket fixtures and HA Recorder. The optional cross-project test also runs the Crocowatt debug binary against a temporary site with simulated hardware.

```sh
uv venv --python 3.14
uv pip install -r requirements-test.txt
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python -m pytest -q
```

With the Crocowatt app checked out alongside this repository, build it first and run the complete integration suite.

```sh
(cd ../app && bash ./scripts/prepare-local-run.sh debug)
CROCOWATT_APP=../app .venv/bin/python -m pytest -q
```
