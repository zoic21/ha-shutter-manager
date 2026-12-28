"""Direct feedback, sensor deadlines, overrides and solar ownership."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.core import State

from custom_components.shutter_manager.engine import Decision, Memory, control, plan
from custom_components.shutter_manager.validation import validate

NOW = datetime(2026, 6, 10, 12, tzinfo=UTC)
STAMP = NOW.timestamp()
KEY = "cover.one"
CFG = validate(
    KEY,
    {
        "temperature": "sensor.indoor",
        "sunlight": "binary_sensor.direct",
        "contacts": ["binary_sensor.left", "binary_sensor.right"],
        "night": {"entity_id": "input_select.house", "state": "Asleep"},
        "away": {"entity_id": "input_select.house", "state": "Out"},
        "position": 20,
    },
)


def state(value, age=1800, **attrs):
    return State(
        "sensor.test", str(value), attrs, last_changed=NOW - timedelta(seconds=age)
    )


@pytest.fixture
def s():
    return {
        KEY: state("open", current_position=100),
        "sun.sun": state("above_horizon", azimuth=150, elevation=35),
        "sensor.indoor": state(27, unit_of_measurement="°C"),
        "binary_sensor.direct": state("on"),
        "input_select.house": state("Home"),
        "binary_sensor.left": state("off"),
        "binary_sensor.right": state("off"),
    }


def step(s, memory=None, seconds=0, **options):
    return control(
        {**CFG, **options},
        s.get,
        NOW + timedelta(seconds=seconds),
        memory or Memory(),
        KEY,
    )


@pytest.mark.parametrize(
    ("threshold", "target", "amin", "amax", "emin", "emax", "minutes", "delay"),
    [
        (23, 30, 70, 160, 10, 57, 5, 2),
        (26, 20, 125, 245, 15, 70, 20, 10),
        (26, 20, 125, 235, 15, 70, 20, 10),
        (26, 20, 130, 230, 15, 70, 20, 10),
    ],
)
def test_four_exposures(s, threshold, target, amin, amax, emin, emax, minutes, delay):
    cfg = dict(
        threshold=threshold,
        position=target,
        azimuth_min=amin,
        azimuth_max=amax,
        elevation_min=emin,
        elevation_max=emax,
        sun_minutes=minutes,
        contact_delay=delay,
    )
    s["sensor.indoor"] = state(threshold)
    assert step(s, **cfg)[2] is None
    s["sensor.indoor"] = state(threshold + 0.1)
    s["binary_sensor.direct"] = state("on", minutes * 60 - 1)
    assert step(s, **cfg)[1] == Decision("wait_sun", wake=STAMP + 1)
    assert step(s, seconds=1, **cfg)[2] == target
    s["binary_sensor.left"] = state("off", delay * 60 - 2)
    s["input_select.house"] = state("Out")
    assert step(s, seconds=1, **cfg)[1] == Decision("wait_contact", wake=STAMP + 2)
    assert step(s, seconds=2, **cfg)[2] == 0
    for az, el in ((amin, 32), (amax, 32), (150, emin), (150, emax)):
        s["sun.sun"] = state("above_horizon", azimuth=az, elevation=el)
        assert step(s, seconds=2, **cfg)[2] is None


@pytest.mark.parametrize(
    "start,end", [(1, 12), (4, 9), (11, 3), (3, 3), (4, 2), (4, 3)]
)
def test_calendar(s, start, end):
    for month in range(1, 13):
        s["binary_sensor.direct"] = State(
            "binary_sensor.direct",
            "on",
            last_changed=NOW.replace(month=month) - timedelta(hours=1),
        )
        expected = (month - start) % 12 <= (end - start) % 12
        cfg = dict(CFG, start_month=start, end_month=end)
        assert (
            plan(cfg, s.get, NOW.replace(month=month), False).source == "solar"
        ) == expected


def test_north(s):
    s["sun.sun"] = state("above_horizon", azimuth=2, elevation=40)
    assert step(s, azimuth_min=320, azimuth_max=35)[2] == 20


def test_cloud_and_hysteresis(s):
    s[KEY] = state("open", current_position=20)
    s["sensor.indoor"] = state(25.6)
    s["binary_sensor.direct"] = state("off", 1199)
    active = Memory(20, True)
    assert step(s, active)[1:] == (Decision("solar", 20, STAMP + 1), None)
    assert step(s, active, 1)[2] == 100
    s["sensor.indoor"] = state(25.5)
    assert step(s, active)[2] == 100
    assert step(s)[2] is None


def test_contact_opens_even_during_descent(s):
    m, _, cmd = step(s)
    assert cmd == 20
    s["binary_sensor.right"] = state("on", 0)
    # Some controllers still report 100 until their first poll.
    m, d, cmd = step(s, m, 1)
    assert d.source == "window" and cmd == 100 and not m.protected
    s[KEY] = state("opening", current_position=70)
    assert step(s, m, 2)[2] is None
    assert step(s, open_on_contact=False)[2] is None


def test_all_contacts_must_be_continuously_closed(s):
    s["binary_sensor.left"] = state("off", 500)
    s["binary_sensor.right"] = state("off", 300)
    assert step(s)[1] == Decision("wait_contact", wake=STAMP + 300)
    s["binary_sensor.right"] = state("unavailable")
    assert step(s)[1].source == "contact_blocked"


def test_night_and_out_of_season_never_force_open(s):
    s["binary_sensor.left"] = state("on")
    s[KEY] = state("closed", current_position=0)
    assert step(s, start_month=7)[2] is None
    s["input_select.house"] = state("Asleep")
    assert step(s, Memory(0, True)) == (Memory(0), Decision("night"), None)
    s["input_select.house"] = state("Home")
    s["sun.sun"] = state("below_horizon")
    assert step(s, Memory(0, True))[2] is None


@pytest.mark.parametrize(
    "key",
    ["sun.sun", "input_select.house", "sensor.indoor", "binary_sensor.direct", KEY],
)
@pytest.mark.parametrize("value", ["unknown", "unavailable", None])
def test_missing_does_not_open_or_close(s, key, value):
    s[KEY] = state("open", current_position=20)
    s[key] = state(value) if value else None
    for m in (Memory(), Memory(20, True)):
        assert step(s, m)[2] is None


def test_hold_on_invalid_measurements_and_inhibit(s):
    for invalid in ("nan", "inf", "-inf", "foo"):
        s["sensor.indoor"] = state(invalid)
        assert step(s)[2] is None
    s["sensor.indoor"] = state("27")
    inhibit = {"entity_id": "binary_sensor.alarm", "state": "on"}
    assert step(s, inhibit=inhibit)[2] is None
    s[inhibit["entity_id"]] = state("on")
    assert step(s, inhibit=inhibit)[2] is None
    s[inhibit["entity_id"]] = state("off")
    assert step(s, inhibit=inhibit)[2] == 20


def test_only_own_protection_reopens(s):
    for pos in (0, 10, 20):
        s[KEY] = state("open", current_position=pos)
        m, _, cmd = step(s)
        assert cmd is None and not m.protected
        s["sensor.indoor"] = state(23)
        assert step(s, m)[2] is None
        s["sensor.indoor"] = state(27)


def test_confirm_then_change_mode_then_release(s):
    m, _, cmd = step(s)
    assert cmd == 20
    for pos in (100, 70, 60):
        s[KEY] = state("open", current_position=pos)
        m, reason, cmd = step(s, m, 10)
        assert cmd is None and reason.source == "pending"
    s[KEY] = state("open", current_position=20)
    m, _, cmd = step(s, m, 20)
    assert m == Memory(20, True) and cmd is None
    s["input_select.house"] = state("Out")
    m, _, cmd = step(s, m, 30)
    assert cmd == 0
    s[KEY] = state("closed", current_position=0)
    s["input_select.house"] = state("Home")
    m, _, cmd = step(s, m, 60)
    assert cmd == 20
    s[KEY] = state("open", current_position=20)
    s["sun.sun"] = state("above_horizon", azimuth=300, elevation=5)
    m, _, cmd = step(s, m, 90)
    assert cmd == 100 and not m.protected
    s[KEY] = state("open", current_position=100)
    assert step(s, m, 99)[2] is None


def test_timeout_not_manual_and_no_retries(s):
    m, _, _ = step(s)
    assert step(s, m, 119)[1].source == "pending"
    m, d, cmd = step(s, m, 120)
    assert (
        m.failed
        and m.manual_since is None
        and d.source == "unconfirmed"
        and cmd is None
    )
    assert step(s, m, 900)[2] is None


def test_external_change_before_first_order_and_manual_restart(s):
    s["sensor.indoor"] = state(21)
    m, _, _ = step(s)
    s[KEY] = state("open", current_position=70)
    s["sensor.indoor"] = state(28)
    m, d, cmd = step(s, m, 1, manual_duration=5)
    assert d == Decision("manual", wake=STAMP + 301) and cmd is None
    restored = Memory(**asdict(m))
    assert step(s, restored, 300, manual_duration=5)[2] is None
    assert step(s, restored, 301, manual_duration=5)[2] == 20


def test_manual_night_policy(s):
    m = Memory(100, manual_since=STAMP)
    assert step(s, m)[1].source == "manual"
    s["input_select.house"] = state("Asleep")
    assert step(s, m)[0].manual_since is None
    assert step(s, m, manual_duration="indefinite")[0].manual_since == STAMP


@pytest.mark.parametrize(
    "bad",
    [
        {"position": 100},
        {"away_position": False},
        {"temperature": "bad"},
        {"contacts": ["binary_sensor.a"] * 2},
        {"azimuth_min": 240},
        {"hysteresis": 0},
        {"threshold": float("inf")},
        {"contact_delay": -1},
        {"night": {"entity_id": "a", "state": "b"}},
        {"observer": False},
        {"manual_duration": True},
        {"observe_only": "false"},
        {"start_month": 0},
    ],
)
def test_invalid_config(bad):
    with pytest.raises(ValueError):
        validate(KEY, {**CFG, **bad})


def test_manual_stop_is_not_undone_by_an_already_open_window(s):
    s[KEY] = state("open", current_position=60)
    s["binary_sensor.left"] = state("on", 90)
    m = Memory(manual_since=STAMP - 60)
    assert step(s, m)[2] is None
    s["binary_sensor.right"] = state("on", 10)
    m, d, cmd = step(s, m)
    assert (d.source, cmd) == ("window", 100)
    s[KEY] = state("open", current_position=100)
    s["binary_sensor.left"] = s["binary_sensor.right"] = state("off", 0)
    assert step(s, m, 30)[1].source == "manual"


def test_pending_release_takes_priority_over_longer_window_delay(s):
    s["binary_sensor.direct"] = state("off", 1190)
    s["binary_sensor.left"] = state("off", 10)
    s["input_select.house"] = state("Out")
    s[KEY] = state("open", current_position=20)
    m, d, cmd = step(s, Memory(20, True))
    assert d == Decision("wait_contact", wake=STAMP + 10) and cmd is None
    assert step(s, m, 10)[2] == 100


def test_night_rearms_once_and_winter_keeps_manual(s):
    rule = Decision("rule", 0, rule="Coucher", scope="common")
    cfg = {**CFG, "start_month": 7}
    manual = Memory(100, manual_since=STAMP - 60)
    assert control(cfg, s.get, NOW, manual, KEY, [rule])[1].source == "manual"
    s["sun.sun"] = state("below_horizon", 30)
    assert control(cfg, s.get, NOW, manual, KEY, [rule])[2] == 0
    stopped = Memory(100, manual_since=STAMP - 10)
    assert control(cfg, s.get, NOW, stopped, KEY, [rule])[1].source == "manual"
    cfg["manual_duration"] = "indefinite"
    assert control(cfg, s.get, NOW, manual, KEY, [rule])[1].source == "manual"


def test_rule_equal_to_solar_target_ends_ownership(s):
    s[KEY] = state("open", current_position=20)
    rule = Decision("rule", 20, rule="Sieste", scope="individual")
    m, d, cmd = control(CFG, s.get, NOW, Memory(20, True), KEY, [rule])
    assert not m.protected and d == rule and cmd is None
    s["sensor.indoor"] = state(20)
    assert step(s, m)[2] is None


def test_rule_cannot_bypass_inhibit_night_or_contact_delay(s):
    rule = Decision("rule", 0)
    cfg = {**CFG, "inhibit": {"entity_id": "input_boolean.lock", "state": "on"}}
    for value in ("on", "unavailable"):
        s["input_boolean.lock"] = state(value)
        assert control(cfg, s.get, NOW, Memory(), KEY, [rule])[1].source == "inhibited"
    s["binary_sensor.left"] = state("off", 100)
    assert control(CFG, s.get, NOW, Memory(), KEY, [rule])[1] == Decision(
        "wait_contact", wake=STAMP + 500
    )
    s[KEY] = state("closed", current_position=0)
    opening = Decision("rule", 100)
    guard = Decision("block_close")
    assert control(CFG, s.get, NOW, Memory(), KEY, [guard, opening])[2] == 100
    s["input_select.house"] = state("Asleep")
    assert control(CFG, s.get, NOW, Memory(), KEY, [opening])[2] is None
