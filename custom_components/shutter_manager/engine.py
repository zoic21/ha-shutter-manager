"""Shutter decisions without I/O. Time and Home Assistant state reads are inputs."""

from dataclasses import dataclass, replace
from datetime import datetime

from .validation import number

CONFIRM_SECONDS = 120


@dataclass(frozen=True, slots=True)
class Decision:
    """A missing target leaves the shutter untouched."""

    source: str
    target: int | None = None
    wake: float | None = None
    rule: str | None = None
    scope: str | None = None


@dataclass(frozen=True, slots=True)
class Memory:
    """Position is the expected destination while pending, otherwise the last reading."""

    position: int | None = None
    protected: bool = False
    sent: float | None = None
    manual_since: float | None = None
    failed: bool = False


def _inside(value, low, high):
    """Strict bounds, including an exposure crossing north."""
    return low < value < high if low < high else value > low or value < high


def _state(sensor):
    if sensor and sensor.state not in ("unknown", "unavailable"):
        return sensor.state
    return None


def _matches(cfg, key, get_state):
    if key not in cfg:
        return False
    test = cfg[key]
    value = _state(get_state(test["entity_id"]))
    return None if value is None else value == test["state"]


def _release(active):
    return Decision("release", 100) if active else Decision("idle")


def plan(cfg, get_state, now, active):
    """Decide whether shade is required. Never infer sun loss from missing data."""
    if _matches(cfg, "inhibit", get_state) is not False:
        return Decision("inhibited")
    if "temperature" not in cfg:
        return Decision("idle")
    start, end = cfg["start_month"], cfg["end_month"]
    in_season = (
        start <= now.month <= end
        if start <= end
        else now.month >= start or now.month <= end
    )
    if not in_season:
        return Decision("season")
    sun = get_state("sun.sun")
    night = _matches(cfg, "night", get_state)
    if night or _state(sun) == "below_horizon":
        return Decision("night")
    if night is None or _state(sun) != "above_horizon":
        return Decision("missing_daylight")

    stamp = now.timestamp()
    contacts = [get_state(entity) for entity in cfg["contacts"]]
    if any(_state(sensor) == "on" for sensor in contacts):
        return Decision("window", 100 if cfg["open_on_contact"] else None)

    light = get_state(cfg["sunlight"])
    temperature = get_state(cfg["temperature"])
    away = _matches(cfg, "away", get_state)
    if away is None or _state(light) not in ("off", "on") or not temperature:
        return Decision("missing_sensor")
    try:
        az = number(sun.attributes.get("azimuth"))
        el = number(sun.attributes.get("elevation"))
        temp = number(temperature.state)
    except ValueError:
        return Decision("missing_sensor")
    if not (0 <= az <= 360 and -90 <= el <= 90):
        return Decision("missing_sensor")
    exposed = _inside(az, cfg["azimuth_min"], cfg["azimuth_max"]) and (
        cfg["elevation_min"] < el < cfg["elevation_max"]
    )
    threshold = cfg["threshold"] - (cfg["hysteresis"] if active else 0)
    if not exposed or temp <= threshold:
        return _release(active)

    sunny = light.state == "on"
    due = (
        light.last_changed.timestamp()
        + 60 * cfg["sun_minutes" if sunny else "shade_minutes"]
    )
    if not sunny and (not active or stamp >= due):
        return _release(active)
    if sunny and not active and stamp < due:
        return Decision("wait_sun", wake=due)
    return Decision(
        "solar", cfg["away_position" if away else "position"], None if sunny else due
    )


def _closing_guard(cfg, get_state, stamp):
    """Check all contacts at dispatch, even on a temperature or mode change."""
    until = 0
    for entity in cfg["contacts"]:
        sensor = get_state(entity)
        if _state(sensor) != "off":
            return Decision("contact_blocked")
        until = max(until, sensor.last_changed.timestamp() + cfg["contact_delay"] * 60)
    if stamp < until:
        return Decision("wait_contact", wake=until)
    return None


def _apply_rules(decision, rules, actual):
    """Local rules precede common rules. A closing veto still allows opening."""
    if decision.source in ("inhibited", "window"):
        return decision
    veto = None
    for rule in rules:
        if rule is None:
            continue
        if rule.source != "block_close":
            decision = rule
            break
        veto = veto or rule
    if veto and decision.target is not None and decision.target < actual:
        return replace(veto, wake=decision.wake)
    return decision


def _manual_hold(memory, now, cfg, get_state):
    """Retain the original start across evaluations and restarts, as in Climate Manager."""
    since = memory.manual_since
    if since is None:
        return None
    duration = cfg["manual_duration"]
    if duration == "night" and (
        datetime.fromtimestamp(since, now.tzinfo).date() < now.date()
        or _night_started(cfg, get_state, since)
    ):
        return None
    until = since + duration * 60 if isinstance(duration, int) else None
    if until is not None and now.timestamp() >= until:
        return None
    return Decision("manual", wake=until)


def _night_started(cfg, get_state, since):
    """A Stop issued during the night must not expire on the very next event."""
    sun = get_state("sun.sun")
    if _state(sun) == "below_horizon" and sun.last_changed.timestamp() > since:
        return True
    return (
        _matches(cfg, "night", get_state)
        and get_state(cfg["night"]["entity_id"]).last_changed.timestamp() > since
    )


def control(cfg, get_state, now, memory, cover, rules=()):
    """Return next memory, explanation and optional order. Only feedback confirms a move."""
    stamp = now.timestamp()
    device = get_state(cover)
    state = _state(device)
    try:
        value = number(device.attributes.get("current_position")) if device else -1
    except ValueError:
        value = -1
    moving = state in ("opening", "closing")
    actual = int(value) if 0 <= value <= 100 and value == int(value) else None
    if actual is None or state not in ("open", "closed", "opening", "closing"):
        return memory, Decision("missing_cover"), None

    solar = plan(cfg, get_state, now, memory.protected)
    decision = _apply_rules(solar, rules, actual)
    # A rule can be closing a shutter outside solar hours. Protect access
    # even if the condition ended while the command was in flight.
    if (
        memory.sent is not None
        and memory.position != 100
        and cfg["open_on_contact"]
        and decision.source != "inhibited"
        and any(_state(get_state(entity)) == "on" for entity in cfg["contacts"])
    ):
        decision = Decision("window", 100)
    window = decision.source == "window" and decision.target == 100
    if memory.sent is not None:
        deadline = memory.sent + CONFIRM_SECONDS
        if not moving and actual == memory.position:
            memory = replace(memory, sent=None)
        elif window and memory.position != 100:
            # Even an IPX that still reports 100 may already be travelling down.
            return (
                Memory(100, sent=stamp, manual_since=memory.manual_since),
                decision,
                100,
            )
        elif stamp >= deadline:
            return Memory(actual, failed=True), Decision("unconfirmed"), None
        else:
            return memory, Decision("pending", memory.position, deadline), None
    elif (
        memory.position is not None and actual != memory.position and not memory.failed
    ):
        memory = Memory(actual, manual_since=stamp)

    if solar.source in ("night", "season"):
        if not rules and cfg["manual_duration"] == "night":
            return Memory(actual), decision, None
        memory = replace(memory, position=actual, protected=False)

    if memory.failed:
        return memory, Decision("unconfirmed"), None
    hold = _manual_hold(memory, now, cfg, get_state)
    if hold:
        # A later opening can still protect access. An already open window must
        # not immediately undo an explicit Stop or a switch to manual.
        if not window or not any(
            _state(sensor := get_state(entity)) == "on"
            and sensor.last_changed.timestamp() > memory.manual_since
            for entity in cfg["contacts"]
        ):
            return replace(memory, position=actual), hold, None
    memory = replace(
        memory, position=actual, manual_since=memory.manual_since if hold else None
    )
    if moving and not (window and state == "closing"):
        return memory, Decision("moving"), None
    target = decision.target
    if decision.source == "rule" and target == actual:
        memory = replace(memory, protected=False)
    if target is None or (actual == target and not (window and state == "closing")):
        return memory, decision, None
    if (
        target > actual
        and decision.source == "rule"
        and _matches(cfg, "night", get_state) is not False
    ):
        return memory, Decision("night"), None
    if target > actual and decision.source == "solar" and not memory.protected:
        return memory, Decision("already_shaded"), None
    if target < actual and (guard := _closing_guard(cfg, get_state, stamp)):
        if decision.wake is not None and (
            guard.wake is None or decision.wake < guard.wake
        ):
            guard = replace(guard, wake=decision.wake)
        return memory, guard, None
    return (
        Memory(
            target,
            protected=decision.source == "solar",
            sent=stamp,
            manual_since=memory.manual_since,
        ),
        decision,
        target,
    )
