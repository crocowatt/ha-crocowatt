# Crocowatt for Home Assistant

The user enters the local EMS address and a normal Crocowatt API token once. Home Assistant (HA) then discovers the attached devices and keeps the monitoring and Energy dashboard sensors up to date over **one read-only WebSocket per EMS**.

| Crocowatt app | HA custom integration |
|---|---|
| Owns device identity, capabilities, measurement quality, power directions and direct hardware readings. | Owns setup, connection recovery, device and entity registration, HA sensor metadata and meter reset handling. |
| Pushes the complete current state, including on reconnect. | Records history and long-term statistics from that point onward through HA Recorder. |

No cloud dependency, polling, command interface, historical import or replay. Discovery covers devices behind the configured EMS. Finding the EMS itself on the LAN is optional future work.

## 1. Shared contract

Add **`GET /api/stream`** as a read-only WebSocket for the latest available measurements and cumulative energy counters. Reuse the bearer authentication and connection management from `/api/realtime/control` while keeping the existing UI stream unchanged.

1. HA sends `Authorization: Bearer <token>` during the upgrade. A standard **viewer** token is sufficient. There is no separate login, subscription request or HA-specific token.
2. Send a complete JSON snapshot on connection and after each completed cycle, normally once per second. Devices update at their own pace. `reported_at_utc_ms` records when the EMS produced the snapshot. Each device's `measured_at_utc_s` stays unchanged until a new reading arrives.
3. Use the same snapshot for discovery, updates and reconnect. During startup, wait for the first valid snapshot. A slow client can skip frames because the next frame is complete. Include a schema version, sequence, platform device ID when available, site totals and device list. Each device carries a stable ID, kind, display name, optional model and serial, availability and supported readings.
4. Reading keys are defined by the schema. Keep supported keys present through outages. A missing key means unsupported, `null` means temporarily unavailable and `0` is a real reading. Ignore unknown optional keys. Reject incompatible major versions before applying any state. Scope sequence checks to the current connection so an EMS restart can reset the sequence.
5. Attach new notifications as an optional `events` array to the next snapshot for each connected client. Keep these out of the cached reconnect snapshot. Forward event codes and selected device and session fields without account details.

In this example, the EMS publishes a snapshot five seconds after the grid meter's last reading.

```json
{
  "version": 1,
  "sequence": 782,
  "reported_at_utc_ms": 1798761600000,
  "ems": {
    "id": "site-8f31",
    "name": "Crocowatt EMS",
    "values": {"consumption_w": 640, "grid_w": 640}
  },
  "devices": [
    {
      "id": "asset:12",
      "kind": "grid_meter",
      "name": "Grid meter",
      "online": true,
      "measured_at_utc_s": 1798761595,
      "values": {
        "grid_w": 640,
        "import_w": 640,
        "export_w": 0,
        "import_kwh": 12450.318,
        "export_kwh": 0
      }
    }
  ]
}
```

## 2. Crocowatt app work

### A1. Build the device inventory

1. Reuse the existing platform device ID. Send `null` if unavailable. Use existing asset IDs with a stable channel suffix for each battery. The stream requires no schema changes or additional persistent state.
2. Join enabled, non-deleted assets to live measurements by ID, following the power-flow route. Include configured devices whose driver is offline. Refresh cached metadata on add, rename, disable, removal and capability changes. In particular, `manager::patch` changes the stored name without reloading the runtime asset. Avoid database scans in the control loop.
3. Expose one device for each identifiable physical unit. A hybrid inverter can supply both a PV channel and a linked battery system. Give that battery a stable ID such as `asset:7:battery`. The current inverter model has one battery channel. If several packs share it, expose their combined reading once. Separate pack readings require support in the driver and plugin SDK.
4. Preserve physical smart-load components. Assign each metered consumption stream to one device so a composite and its meter never publish duplicate energy.

### A2. Normalize the latest measurements

Use the existing `compute_asset_power` conventions. Positive grid power means import and positive battery power means discharge. Raw inverter battery power has the opposite sign. Use the solar channel for PV production because hybrid AC output can include battery discharge.

| HA device | Latest readings | Hardware kWh counters |
|---|---|---|
| Crocowatt EMS | Total consumption, grid, total PV and total battery power, combined battery state of charge and capacity | PV production, battery charge and discharge totals |
| Grid meter | Signed grid power, separate import and export power, available phase powers | Import and export |
| PV inverter | Production power | Production |
| Battery system | State of charge, capacity and signed power | Charge and discharge |
| Smart load | Consumption power and measured status | Consumption |
| EV charger | Power, charger state, active charging mode and selected EV name | Energy delivered across sessions |
| Submeter, when present | Measured power | Consumption where supported |

1. Compute total consumption as `grid_w + solar_w + battery_w`. This includes EV charging and smart loads. The existing `home_w()` subtracts both. Only the enabled grid meter contributes to grid totals.
2. Include monitor-only inverters. Weight combined state of charge by usable capacity when all capacities and readings are known. With one battery, use its own reading. Leave the combined percentage unavailable if multiple batteries cannot be weighted reliably.
3. Share the 30-second freshness rule in `manager::process_asset_status_events`. Exclude absent equipment from the calculation and mark dependent totals unavailable when a required input goes stale. Use actual relay feedback and charger state. A command or setpoint cannot confirm a device's status.

### A3. Forward the hardware counters

1. Read the latest device registers and convert Wh to kWh. Combine the supported high and low grid registers per direction. Keep import and export separate, as well as charge and discharge. Use the charger’s lifetime register across sessions.
2. Forward zero and subsequent readings immediately after a reset. Home Assistant owns the statistics. The stream adds no database tables, settings, counter baselines or historical synchronization.
3. Sum the current registers of enabled solar and battery devices. Adding or removing equipment changes these sums. If a contributing meter is missing or stale, suppress the incomplete total. Power-only devices have no estimated kWh sensor.

### A4. Publish and document the stream

Extend `register_realtime_routes` and reuse the delivery logic in `realtime_hub::publish_cycle`. Keep the latest energy snapshot separate from the control payload. Serialize once per cycle when energy clients are connected, bound pending writes and retain credential rechecks. Accept no application commands. Update the app's OpenAPI WebSocket schema and architecture notes, including units, availability and counter behavior.

## 3. HA integration work

1. **Setup.** Create `custom_components/crocowatt` with a [local push manifest](https://contributors.home-assistant.io/core/integrations/manifest/), config flow, and English and Dutch labels. Validate the first snapshot, check the platform ID and normalized address for duplicates, and allow address changes and token replacement for the same EMS. Prefer verified `wss://` where available. Explain that [plain WebSocket exposes the token in transit](https://www.rfc-editor.org/rfc/rfc6455.html#section-10.6). Keep it out of URLs, logs and diagnostics.
2. **Connection.** Run one asynchronous reader per entry. Feed a [push coordinator](https://contributors.home-assistant.io/core/integrations/fetching-data/) without an update interval. Update only changed states. Stop the socket, listeners and retries on unload.
3. **Recovery.** Mark sensors unavailable on stream loss or timeout. Retry transient failures with bounded exponential backoff and jitter. Replace state from the first valid snapshot on reconnect. A rejected token (`401`) or authorization loss (`1008` on this stream) starts [reauthentication](https://contributors.home-assistant.io/core/integrations/setup-failures/). Explain incomplete EMS setup (`428`) and unsupported firmware separately.
4. **Discovery.** Register the EMS first, then [link devices through it](https://contributors.home-assistant.io/core/integrations/device-registry/). Derive entity unique IDs from the platform ID, asset channel and metric key. When the platform ID is absent, scope entities to the Home Assistant config entry instead. Reconcile inventory while connected. Preserve user names and IDs through renames and outages. Allow cleanup of confirmed removals. A stale device affects only its own readings and dependent totals.
5. **Sensors.** Expose read-only sensors using the table above. Use translated enum states for charger status and mode and a binary sensor for measured on/off feedback. No switches, services or writes to Crocowatt.
6. **Events.** Process notifications independently of sensor changes. Show the latest event on the EMS event entity and fire `crocowatt_event` for automations with the corresponding Home Assistant device ID.

### Energy dashboard mapping

| Reading | HA device class | HA state class | Unit |
|---|---|---|---|
| Instantaneous power | `power` | `measurement` | W |
| Hardware energy counters and their sums | `energy` | `total_increasing` | kWh |
| Battery state of charge | `battery` | `measurement` | % |
| Battery capacity | `energy_storage` | `measurement` | kWh |

These follow [HA's sensor statistics rules](https://contributors.home-assistant.io/core/entities/sensor/#long-term-statistics) and [Energy dashboard requirements](https://www.home-assistant.io/docs/energy/faq/). HA recommends `total_increasing` for increasing counters that can periodically reset to zero.

Document the user's selections in Energy settings. Use the grid meter's import/export pair, each inverter's solar production and each battery's charge/discharge pair. This lets HA account for resets independently. Combined counters can jump if the membership changes or a single meter resets. Selecting both individual and combined readings counts energy twice. Add smart loads and chargers under individual devices. Leave existing dashboard choices untouched.

## 4. Delivery and acceptance

1. **Agree on fixtures.** Capture v1 examples for grid only, hybrid plus charger, multiple inverters and batteries, and an offline device. Use the same fixtures in app and HA tests.
2. **Deliver grid monitoring end to end.** Implement the app stream, inventory and hardware grid counters alongside HA setup and reconnect. Verify one viewer-token connection, no polling, and both grid directions selectable in Energy. Test invalid and revoked tokens, skipped frames, an attempted command and existing control-stream clients.
3. **Complete the device matrix.** Add remaining device types and aggregates. Test power signs, missing phases, unequal battery capacities, composite loads, session changes, register resets, device replacement and an EMS restart.
4. **Validate in HA.** Disconnect HA while the meter records 0.5 kWh. Reconnect and verify one 0.5 kWh increase, no duplicate entities and no replay. HA cannot reconstruct when that energy was used during the gap. Check token revocation, live inventory changes, clean reload and long-term statistics for every dashboard source.
