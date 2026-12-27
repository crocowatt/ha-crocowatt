"""Verify Energy dashboard statistics from a real Crocowatt config entry."""

from datetime import timedelta

import pytest
import test_integration
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
    get_start_time,
    statistics_during_period,
)
from test_integration import eventually, setup, state

ems = test_integration.ems

pytestmark = [
    pytest.mark.usefixtures("recorder_mock", "enable_custom_integrations"),
    pytest.mark.freeze_time("2026-01-01 10:56:00", tick=True, real_asyncio=True),
]


async def hourly_statistics(hass, freezer, start, entities):
    """Compile the last five minutes of the hour and read Recorder's totals."""
    await async_wait_recording_done(hass)
    freezer.move_to(start + timedelta(minutes=5))
    do_adhoc_statistics(hass, start=start)
    await async_wait_recording_done(hass)
    return await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        start.replace(minute=0),
        None,
        entities,
    )


async def test_hourly_grid_energy_after_outage(hass, ems, freezer):
    """Count only the changes since discovery, once per direction across a gap."""
    start = get_start_time(dt_util.utcnow())
    await setup(hass, ems)
    imported = state(hass, "asset:12:import_kwh").entity_id
    exported = state(hass, "asset:12:export_kwh").entity_id

    grid = ems.frame["devices"][0]
    grid["online"] = False
    await ems.push()
    await eventually(lambda: hass.states.get(imported).state == STATE_UNAVAILABLE)

    grid["online"] = True
    grid["values"]["import_kwh"] += 0.5
    grid["values"]["export_kwh"] += 0.125
    await ems.push()
    await eventually(lambda: hass.states.get(imported).state == "12450.818")

    stats = await hourly_statistics(hass, freezer, start, {imported, exported})
    assert stats[imported][0]["sum"] == pytest.approx(0.5)
    assert stats[exported][0]["sum"] == pytest.approx(0.125)


async def test_hourly_grid_energy_across_meter_reset(hass, ems, freezer):
    """Publish raw readings and let Recorder sum both sides of a hardware reset."""
    start = get_start_time(dt_util.utcnow())
    await setup(hass, ems)
    imported = state(hass, "asset:12:import_kwh").entity_id
    values = ems.frame["devices"][0]["values"]
    for reading in (12450.818, 0.125, 0.25):
        values["import_kwh"] = reading
        await ems.push()
        await eventually(
            lambda reading=reading: hass.states.get(imported).state == str(reading)
        )

    stats = await hourly_statistics(hass, freezer, start, {imported})
    assert stats[imported][0]["state"] == pytest.approx(0.25)
    assert stats[imported][0]["sum"] == pytest.approx(0.5 + 0.25)
