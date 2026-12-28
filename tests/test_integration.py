"""Start Home Assistant with simulated shutters and record, never transmit, calls."""

from pathlib import Path

import pytest
import pytest_asyncio
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.shutter_manager import DOMAIN, controller

LIVE = "cover.kitchen"
DRY = "cover.lounge"
SETTINGS = {
    "temperature": "sensor.room",
    "sunlight": "binary_sensor.direct",
    "contacts": ["binary_sensor.window"],
    "start_month": 1,
    "end_month": 12,
    "sun_minutes": 0,
    "contact_delay": 0,
}
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def setup(tmp_path, monkeypatch):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).parents[1] / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    hass.config.skip_pip = True

    def finish_startup(hass, delay, begin):
        assert delay == 60
        begin(None)
        return lambda: None

    monkeypatch.setattr(controller, "async_call_later", finish_startup)
    cfg = {
        "homeassistant": {
            "time_zone": "Europe/Paris",
            "country": "FR",
            "language": "fr",
        },
        DOMAIN: {LIVE: {**SETTINGS, "observe_only": False}, DRY: SETTINGS},
    }
    calls = []

    async def record(call):
        calls.append(dict(call.data))

    try:
        assert await bootstrap.async_load_base_functionality(hass)
        assert await async_setup_component(hass, DOMAIN, cfg)
        assert DOMAIN in hass.data
        hass.services.async_register("cover", "set_cover_position", record)
        await hass.async_start()
        await hass.async_block_till_done()
        for key in (LIVE, DRY):
            hass.states.async_set(
                key, "open", {"current_position": 100, "supported_features": 15}
            )
        hass.states.async_set("binary_sensor.window", "off")
        hass.states.async_set(
            "sun.sun", "above_horizon", {"azimuth": 160, "elevation": 30}
        )
        hass.states.async_set("binary_sensor.direct", "on")
        hass.states.async_set("sensor.room", "23", {"unit_of_measurement": "°C"})
        await hass.async_block_till_done()
        yield hass, calls
    finally:
        await hass.async_stop()


async def heat(hass):
    hass.states.async_set("sensor.room", "27", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()


async def status(hass):
    return await hass.services.async_call(
        DOMAIN, "status", {}, blocking=True, return_response=True
    )


async def test_watch_and_feedback(setup):
    hass, calls = setup
    assert (await status(hass))[LIVE]["source"] == "idle"
    await heat(hass)
    assert calls == [{"entity_id": LIVE, "position": 30}]
    dry = (await status(hass))[DRY]
    assert dry["observe_only"] and dry["target"] == 30 and not dry["protected"]
    hass.states.async_set(
        LIVE, "closing", {"current_position": 70, "supported_features": 15}
    )
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "pending"
    hass.states.async_set(
        LIVE, "open", {"current_position": 30, "supported_features": 15}
    )
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["protected"]
    hass.states.async_set("binary_sensor.window", "on")
    await hass.async_block_till_done()
    assert [c["position"] for c in calls] == [30, 100]


async def test_manual_and_resume(setup):
    hass, calls = setup

    async def set_auto(value):
        await hass.services.async_call(
            DOMAIN, "set_auto", {"cover": LIVE, "enabled": value}, blocking=True
        )
        await hass.async_block_till_done()

    await set_auto(False)
    await heat(hass)
    assert (await status(hass))[LIVE]["manual"] and not calls
    await set_auto(True)
    assert len(calls) == 1
    await set_auto(True)
    assert len(calls) == 1


async def test_reject_incompatible_cover_and_units(setup):
    hass, calls = setup
    hass.states.async_set(
        LIVE, "open", {"current_position": 100, "supported_features": 3}
    )
    await heat(hass)
    assert (await status(hass))[LIVE]["source"] == "unsupported"
    hass.states.async_set(
        LIVE, "open", {"current_position": 100, "supported_features": 15}
    )
    hass.states.async_set("sensor.room", "81", {"unit_of_measurement": "°F"})
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "temperature_unit"
    assert not calls


async def test_failure_does_not_retry(setup):
    hass, calls = setup

    async def fail(call):
        calls.append(call.data["position"])
        raise HomeAssistantError("test")

    hass.services.async_register("cover", "set_cover_position", fail)
    await heat(hass)
    assert (await status(hass))[LIVE]["source"] == "unconfirmed"
    hass.states.async_set("sensor.room", "28", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    assert calls == [30]


async def test_stop_interrupts_pending_and_cancels_deadline(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    await heat(hass)
    assert LIVE in manager._timers

    async def stop(_):
        pass

    hass.services.async_register("cover", "stop_cover", stop)
    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": LIVE}, blocking=True
    )
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["manual"] and not manager._timers
    assert len(calls) == 1
    assert manager._snapshot()[LIVE]["manual_since"] is not None
    assert DRY not in manager._snapshot()


async def test_missing_contact_and_stop_listening(setup):
    hass, calls = setup
    hass.states.async_set("binary_sensor.window", "unavailable")
    await heat(hass)
    assert (await status(hass))[LIVE]["source"] == "contact_blocked"
    manager = hass.data[DOMAIN]
    manager.stop()
    hass.states.async_set("binary_sensor.window", "off")
    await hass.async_block_till_done()
    assert not calls and not manager._timers


async def test_manual_timer_restored_without_restarting_it(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    manager.shutters[LIVE]["manual_duration"] = 10
    manager.set_auto(LIVE, False)
    await heat(hass)
    due = (await status(hass))[LIVE]["wake"]
    data = manager._snapshot()
    manager.stop()
    await manager.store.async_save(data)
    saved = await manager.store.async_load()
    restored = controller.Controller(hass, manager.shutters, manager.store, saved)
    restored.start()
    await hass.async_block_till_done()
    try:
        assert restored.memory[LIVE].manual_since + 600 == due
        assert restored.status[LIVE]["wake"] == due
        assert restored.status[LIVE]["manual"] and not calls
    finally:
        restored.stop()
