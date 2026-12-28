"""Start Home Assistant with simulated shutters and record, never transmit, calls."""

from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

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
async def setup(tmp_path, monkeypatch, request):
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
        DOMAIN: getattr(
            request, "param", {LIVE: {**SETTINGS, "observe_only": False}, DRY: SETTINGS}
        ),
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
    await restored.async_start()
    await hass.async_block_till_done()
    try:
        assert restored.memory[LIVE].manual_since + 600 == due
        assert restored.status[LIVE]["wake"] == due
        assert restored.status[LIVE]["manual"] and not calls
    finally:
        restored.stop()


def switch(entity="input_boolean.movie"):
    return {"condition": "state", "entity_id": entity, "state": "on"}


def local(conditions, target=50, **options):
    return {"name": "Cinéma", "conditions": conditions, "target": target, **options}


def configure(*rules, common=(), live=None, dry=None):
    cfg = {
        LIVE: {**(live or {}), "rules": list(rules)},
        DRY: dry or {},
        "common_rules": list(common),
    }
    return pytest.mark.parametrize("setup", [cfg], indirect=True)


NIGHT = {
    "name": "Soir",
    "conditions": switch("input_boolean.evening"),
    "targets": {LIVE: "close", DRY: 15},
}


@configure(
    local(switch(), 45, enabled=False),
    local(switch(), 40),
    local(switch(), 35),
    common=[NIGHT, {**NIGHT, "targets": {LIVE: 10}}],
    live={**SETTINGS, "observe_only": False},
)
async def test_individual_then_common_then_solar(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    assert manager._rules[LIVE][2] is manager._rules[DRY][0]
    hass.states.async_set("input_boolean.movie", "on")
    hass.states.async_set("input_boolean.evening", "on")
    await heat(hass)
    result = await status(hass)
    assert (result[LIVE]["rule"], result[LIVE]["scope"]) == ("Cinéma", "individual")
    assert result[DRY]["scope"] == "common" and result[DRY]["target"] == 15
    assert calls == [{"entity_id": LIVE, "position": 40}]
    hass.states.async_set(
        LIVE, "open", {"current_position": 40, "supported_features": 15}
    )
    hass.states.async_set("input_boolean.movie", "off")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["rule"] == "Soir"
    assert [call["position"] for call in calls] == [40, 0]
    hass.states.async_set(
        LIVE, "closed", {"current_position": 0, "supported_features": 15}
    )
    hass.states.async_set("input_boolean.evening", "off")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "already_shaded"
    assert (await status(hass))[DRY]["source"] == "idle"
    assert len(calls) == 2


@configure(
    local(switch(), "close"),
    live={
        "observe_only": False,
        "contacts": ["binary_sensor.window"],
        "contact_delay": 0,
    },
)
async def test_rules_without_solar_still_respect_manual_and_contacts(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    hass.states.async_set("sun.sun", "below_horizon")
    manager.set_auto(LIVE, False)
    hass.states.async_set("input_boolean.movie", "on")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "manual"
    hass.states.async_set("binary_sensor.window", "unavailable")
    manager.set_auto(LIVE, True)
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "contact_blocked"
    assert not calls
    hass.states.async_set("binary_sensor.window", "off")
    await hass.async_block_till_done()
    assert calls == [{"entity_id": LIVE, "position": 0}]
    hass.states.async_set("input_boolean.movie", "off")
    hass.states.async_set("binary_sensor.window", "on")
    await hass.async_block_till_done()
    assert [call["position"] for call in calls] == [0, 100]


@configure(
    local(switch(), "block_close"),
    local(switch("input_boolean.pause"), "pause"),
    common=[NIGHT],
    live=SETTINGS,
)
async def test_block_descent_only_and_pause(setup):
    hass, calls = setup
    hass.states.async_set("input_boolean.movie", "on")
    await heat(hass)
    assert (await status(hass))[LIVE]["source"] == "block_close"
    hass.states.async_set("input_boolean.evening", "on")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "block_close"
    hass.states.async_set("input_boolean.pause", "on")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "pause"
    hass.states.async_set("input_boolean.pause", "off")
    hass.states.async_set("input_boolean.movie", "off")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["target"] == 0
    hass.states.async_set("input_boolean.evening", "off")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["source"] == "solar"
    assert not calls


@configure(
    local(
        {
            "not": [
                {
                    "condition": "numeric_state",
                    "entity_id": "sensor.outside",
                    "above": "input_number.limit",
                }
            ]
        },
        required=True,
    ),
    common=[NIGHT],
)
async def test_native_not_missing_dynamic_threshold_and_recovery(setup, monkeypatch):
    from homeassistant.helpers import condition

    hass, calls = setup

    async def no_recompile(*args):
        pytest.fail("La configuration ne doit être validée qu’au chargement")

    monkeypatch.setattr(condition, "async_validate_conditions_config", no_recompile)
    hass.states.async_set("input_boolean.evening", "on")
    hass.states.async_set("input_number.limit", "22")
    for value, expected in (
        ("unavailable", None),
        ("nan", None),
        ("22", 50),
        ("23", 0),
    ):
        hass.states.async_set("sensor.outside", value)
        await hass.async_block_till_done()
        result = (await status(hass))[LIVE]
        assert result["target"] == expected
        if expected is None:
            assert result["source"] == "missing_rule_input"
    hass.states.async_set("input_number.limit", "24")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["target"] == 50 and not calls


@configure(
    local(
        {
            "or": [
                switch(),
                {
                    "condition": "template",
                    "value_template": "{{ is_state('input_boolean.guest', 'on') }}",
                },
            ]
        }
    ),
    dry={
        "rules": [
            local({"condition": "switch.is_on", "target": {"entity_id": "switch.lamp"}})
        ]
    },
)
async def test_template_and_platform_subscriptions_are_local_and_removed(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    hass.states.async_set("input_boolean.movie", "off")
    hass.states.async_set("switch.lamp", "off")
    await hass.async_block_till_done()
    first = manager.status[LIVE]
    hass.states.async_set("switch.lamp", "on")
    await hass.async_block_till_done()
    assert manager.status[LIVE] is first and manager.status[DRY]["target"] == 50
    hass.states.async_set("input_boolean.guest", "on")
    await hass.async_block_till_done()
    assert manager.status[LIVE]["target"] == 50
    manager.stop()
    hass.states.async_set("switch.lamp", "off")
    hass.states.async_set("input_boolean.guest", "off")
    await hass.async_block_till_done()
    assert not manager._listeners and not manager._timers and not calls
    assert manager.status[LIVE]["target"] == manager.status[DRY]["target"] == 50


@configure(local({**switch(), "for": {"seconds": 10}}, activation=1, deactivation=2))
async def test_exact_native_duration_and_rule_delays(setup, monkeypatch):
    hass, _ = setup
    manager = hass.data[DOMAIN]
    hass.states.async_set("input_boolean.movie", "on")
    start = hass.states.get("input_boolean.movie").last_changed
    now = dt_util.as_local(start) + timedelta(seconds=1)
    monkeypatch.setattr(dt_util, "now", lambda: now)
    monkeypatch.setattr(dt_util, "utcnow", lambda: now)
    await hass.async_block_till_done()
    assert abs(manager.status[LIVE]["wake"] - start.timestamp() - 10.001) < 0.01
    now += timedelta(seconds=10)
    await manager._refresh(LIVE)
    due = now.timestamp() + 60
    assert manager.status[LIVE]["wake"] == due
    now += timedelta(seconds=30)
    await manager._refresh(LIVE)
    assert (
        manager.status[LIVE]["wake"] == due and manager.status[LIVE]["target"] is None
    )
    now += timedelta(seconds=30)
    await manager._refresh(LIVE)
    assert manager.status[LIVE]["target"] == 50
    hass.states.async_set("input_boolean.movie", "off")
    await hass.async_block_till_done()
    assert manager.status[LIVE]["wake"] == now.timestamp() + 120
    assert manager.status[LIVE]["target"] == 50
    now += timedelta(seconds=120)
    await manager._refresh(LIVE)
    assert manager.status[LIVE]["target"] is None


@configure(
    local({"condition": "time", "after": "input_datetime.start", "before": "12:00:00"})
)
async def test_time_helper_reschedules_at_the_exact_second(setup, monkeypatch):
    hass, _ = setup
    manager = hass.data[DOMAIN]
    now = dt_util.now().replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    monkeypatch.setattr(dt_util, "now", lambda: now)
    for minute, second in [(5, 7), (1, 14)]:
        hass.states.async_set(
            "input_datetime.start",
            f"09:{minute:02}:{second:02}",
            {"hour": 9, "minute": minute, "second": second},
        )
        await hass.async_block_till_done()
        assert manager.status[LIVE]["wake"] == now.timestamp() + minute * 60 + second
        assert manager.status[LIVE]["target"] is None
    now += timedelta(seconds=74)
    await manager._refresh(LIVE)
    assert manager.status[LIVE]["target"] == 50
    assert (
        manager.status[LIVE]["wake"]
        == now.replace(hour=12, minute=0, second=0).timestamp()
    )


@configure(
    local({"condition": "zone", "zone": "zone.home", "entity_id": "person.alex"}),
    dry={
        "rules": [
            local({"condition": "sun", "after": "sunrise", "after_offset": "00:30:00"})
        ]
    },
)
async def test_native_sun_and_zone(setup):
    hass, _ = setup
    manager = hass.data[DOMAIN]
    assert manager._rules[DRY][0].sun_events == {("sunrise", timedelta(minutes=30))}
    hass.states.async_set(
        "zone.home", "1", {"latitude": 45, "longitude": 4, "radius": 150}
    )
    hass.states.async_set("person.alex", "home", {"latitude": 45, "longitude": 4})
    await hass.async_block_till_done()
    assert manager.status[LIVE]["target"] == 50
    hass.states.async_set("person.alex", "not_home", {"latitude": 47, "longitude": 4})
    await hass.async_block_till_done()
    assert manager.status[LIVE]["target"] is None


@configure(
    local(
        {
            "condition": "numeric_state",
            "entity_id": "sensor.room",
            "value_template": "{{ state.state | float(0) + states('input_number.offset') | float(0) }}",
            "above": 24,
        }
    )
)
async def test_numeric_template_watches_secondary_entity(setup, caplog):
    hass, _ = setup
    assert not any(
        record.levelname == "ERROR" for record in caplog.get_records("setup")
    )
    assert (await status(hass))[LIVE]["target"] is None
    hass.states.async_set("input_number.offset", "2")
    await hass.async_block_till_done()
    assert (await status(hass))[LIVE]["target"] == 50


async def test_reject_invalid_native_conditions_without_partial_start(setup):
    hass, calls = setup
    manager = hass.data[DOMAIN]
    for bad in [
        {"condition": "trigger", "id": "auto"},
        {"condition": "invalid.unknown"},
        {"not": []},
        {**switch(), "enabled": False},
        {"and": [{**switch(), "enabled": False}]},
    ]:
        cfg = {LIVE: {**manager.shutters[LIVE], "rules": [local(switch()), local(bad)]}}
        replacement = controller.Controller(hass, cfg, manager.store, {})
        with pytest.raises(ValueError, match="Cinéma"):
            await replacement.async_start()
        assert not replacement._listeners and not replacement._ready
    assert not calls
