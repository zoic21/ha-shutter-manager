"""Watch dependencies, coalesce events and arm one deadline per shutter."""

import logging
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime

from homeassistant.components.cover import CoverEntityFeature
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_STOP,
    UnitOfTemperature,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .conditions import Rule
from .engine import CONFIRM_SECONDS, Decision, Memory, control

_LOGGER = logging.getLogger(__name__)
STARTUP_DELAY = 60


class Controller:
    """The event and timer model follows Climate Manager. No device I/O inside control."""

    def __init__(self, hass, shutters, store, saved):
        self.hass = hass
        self.shutters = shutters
        self.store = store
        self.memory = {}
        self.status = {}
        self._watched = defaultdict(set)
        self._rules = defaultdict(list)
        self._listeners = []
        self._timers = {}
        self._queued = set()
        self._ready = False
        for key, cfg in shutters.items():
            entities = {key, *cfg["contacts"]}
            if "temperature" in cfg:
                entities.update((cfg["sunlight"], cfg["temperature"]))
            if "temperature" in cfg or cfg["manual_duration"] == "night":
                entities.add("sun.sun")
            for option in ("night", "away", "inhibit"):
                if option in cfg:
                    entities.add(cfg[option]["entity_id"])
            for entity in entities:
                self._watched[entity].add(key)
            self.status[key] = {"source": "startup"}
            self.memory[key] = (
                Memory() if cfg["observe_only"] else Memory(**saved.get(key, {}))
            )

    async def async_start(self, common=()):
        """Compile local rules first and share each common tree across its targets."""
        try:
            for key, cfg in self.shutters.items():
                for item in cfg["rules"]:
                    await self._add_rule(item, key)
            for item in common:
                await self._add_rule(item)
        except BaseException:
            self.stop()
            raise
        self._listeners.extend(
            [
                async_track_state_change_event(self.hass, self._watched, self._change),
                self.hass.bus.async_listen(EVENT_CALL_SERVICE, self._service),
                self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self.stop),
            ]
        )
        self._listeners.append(async_at_started(self.hass, self._startup))

    async def _add_rule(self, item, cover=None):
        if not item.get("enabled", True):
            return
        rule = Rule(item, cover)
        self._listeners.append(rule.close)
        await rule.prepare(self.hass, self._queue)
        for key in rule.targets:
            self._rules[key].append(rule)
        for entity, _, _ in rule.inputs:
            self._watched[entity].update(rule.targets)

    @callback
    def _startup(self, _):
        self._listeners.append(async_call_later(self.hass, STARTUP_DELAY, self._begin))

    @callback
    def _begin(self, _):
        self._ready = True
        for key in self.shutters:
            self._queue(key)

    @callback
    def stop(self, _=None):
        self._ready = False
        for cancel in self._listeners:
            cancel()
        for _, cancel in self._timers.values():
            cancel()
        self._timers.clear()
        self._listeners.clear()

    @callback
    def _change(self, event):
        for key in self._watched[event.data["entity_id"]]:
            self._queue(key)

    @callback
    def _service(self, event):
        data = event.data
        service = data.get("service")
        if data.get("domain") != "cover" or service not in (
            "stop_cover",
            "toggle",
            "set_cover_position",
            "open_cover",
            "close_cover",
        ):
            return
        if not event.context.user_id and service != "stop_cover":
            return
        targets = data.get("service_data", {}).get("entity_id") or []
        if isinstance(targets, str):
            targets = [part.strip() for part in targets.split(",")]
        for key in self.shutters:
            if key in targets or "all" in targets:
                self.set_auto(key, False)

    @callback
    def set_auto(self, key, enabled):
        previous = self.memory[key]
        if enabled and previous.manual_since is None and not previous.failed:
            return  # Do not discard an order or lose ownership on a redundant Auto.
        self._remember(
            key, Memory() if enabled else Memory(manual_since=dt_util.now().timestamp())
        )
        self._queue(key)

    def _remember(self, key, memory):
        if self.memory[key] != memory:
            self.memory[key] = memory
            if not self.shutters[key]["observe_only"]:
                self.store.async_delay_save(self._snapshot, 1)

    def _snapshot(self):
        return {
            k: asdict(m)
            for k, m in self.memory.items()
            if not self.shutters[k]["observe_only"]
        }

    @callback
    def _queue(self, key):
        if self._ready and key not in self._queued:
            self._queued.add(key)
            self.hass.async_create_task(self._refresh(key), eager_start=False)

    def _arm(self, key, deadline):
        @callback
        def wake(_):
            self._timers.pop(key, None)
            self._queue(key)

        if key in self._timers:
            current, cancel = self._timers[key]
            if current == deadline:
                return
            cancel()
            self._timers.pop(key)
        if deadline is None:
            return
        timer = async_track_point_in_utc_time(
            self.hass, wake, datetime.fromtimestamp(deadline, UTC)
        )
        self._timers[key] = deadline, timer

    async def _refresh(self, key):
        self._queued.discard(key)
        if not self._ready:
            return
        cfg = self.shutters[key]
        now = dt_util.now()
        get_state = self.hass.states.get
        device = get_state(key)
        previous = self.memory[key]
        deadlines = []
        # Keep delays running even when a higher-priority rule masks this one.
        matches = [
            rule.evaluate(key, get_state, now, deadlines) for rule in self._rules[key]
        ]
        memory, decision, command = control(cfg, get_state, now, previous, key, matches)
        if command is not None:
            features = device.attributes.get("supported_features", 0)
            unit = (
                get_state(cfg["temperature"])
                if decision.source in ("solar", "release")
                else None
            )
            if (
                not isinstance(features, int)
                or not features & CoverEntityFeature.SET_POSITION
            ):
                decision = Decision("unsupported")
                command, memory = None, previous
            elif (
                unit
                and unit.attributes.get("unit_of_measurement")
                != UnitOfTemperature.CELSIUS
            ):
                decision = Decision("temperature_unit")
                command, memory = None, previous
            elif cfg["observe_only"]:
                command, memory = None, previous
        self._remember(key, memory)
        if command is not None:
            deadlines.append(memory.sent + CONFIRM_SECONDS)
        if decision.wake is not None:
            deadlines.append(decision.wake)
        due = min(deadlines, default=None)
        self._arm(key, due)
        self.status[key] = {
            "source": decision.source,
            "rule": decision.rule,
            "scope": decision.scope,
            "target": decision.target,
            "actual": device.attributes.get("current_position") if device else None,
            "protected": memory.protected and memory.sent is None,
            "pending": memory.sent is not None,
            "manual": memory.manual_since is not None,
            "observe_only": cfg["observe_only"],
            "wake": due,
        }
        if command is None:
            return
        try:
            await self.hass.services.async_call(
                "cover",
                "set_cover_position",
                {"entity_id": key, "position": command},
                blocking=True,
            )
        except (HomeAssistantError, ValueError, TimeoutError) as exc:
            _LOGGER.warning("Commande non confirmée pour %s : %s", key, exc)
            if self.memory[key] is memory:
                self._remember(key, Memory(failed=True))
                self._queue(key)
