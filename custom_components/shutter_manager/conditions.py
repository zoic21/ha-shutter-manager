"""Native HA conditions, adapted from Climate Manager without its internal schedule."""

from contextlib import ExitStack
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, time, timedelta

import probatio
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import condition
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    TrackTemplate,
    async_track_sunrise,
    async_track_sunset,
    async_track_template_result,
)
from homeassistant.helpers.template import Template
from homeassistant.helpers.trace import trace_clear
from homeassistant.util import dt as dt_util

from .engine import Decision
from .validation import number, require

MISSING = (None, "unknown", "unavailable")
GROUPS = {
    "and": condition.AndConditionChecker,
    "or": condition.OrConditionChecker,
    "not": condition.NotConditionChecker,
}


def _list(value):
    return value if isinstance(value, list) else [value]


class Rule:
    """One compiled condition tree, including for a rule shared by several shutters."""

    def __init__(self, item, cover=None):
        self.item = item
        self.scope = "individual" if cover else "common"
        self.targets = {cover: item["target"]} if cover else item["targets"]
        self.active = False
        self.due = None
        self.inputs = set()
        self.checks = []
        self.hours = set()
        self.durations = set()
        self.time_entities = set()
        self.templates = []
        self.sun_events = set()
        self.platforms = []
        self.poll = False
        self._cleanup = ExitStack()

    def close(self):
        self._cleanup.close()

    async def prepare(self, hass, queue):
        raw = deepcopy(_list(self.item["conditions"]))
        try:
            configs = await condition.async_validate_conditions_config(
                hass, cv.CONDITIONS_SCHEMA(raw)
            )
            self.checks = await self._compile(hass, configs)
            for checker in self.checks:
                self._cleanup.callback(checker.async_unload)
            await self._listen(hass, queue)
        except (
            HomeAssistantError,
            probatio.Invalid,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
        ) as err:
            raise ValueError(
                f"{self.item['name']} · condition invalide : {err}"
            ) from err

    async def _compile(self, hass, configs):
        checks = []
        # Every successfully constructed subtree owns its children, including on failure.
        with ExitStack() as pending:
            for config in configs:
                if config.get("enabled") is False:
                    continue
                require(
                    config.get("enabled", True) is True,
                    "Activation de condition dynamique non prise en charge",
                )
                kind = config["condition"]
                if kind in GROUPS:
                    children = await self._compile(hass, config["conditions"])
                    checker = GROUPS[kind](hass, children)
                    await checker.async_setup()
                else:
                    checker = await self._leaf(hass, config)
                pending.callback(checker.async_unload)
                checks.append(checker)
            require(checks, "Aucune condition active")
            pending.pop_all()
        return checks

    async def _leaf(self, hass, config):
        kind = config["condition"]
        require(
            kind != "trigger",
            "Un volet ne possède pas de déclencheur d’automatisation",
        )
        ids = condition.async_extract_entities(config)
        options = config.get("options", {})
        duration = config.get("for", options.get("for"))
        template = config.get("value_template")
        if kind in ("state", "numeric_state"):
            require(ids, "Entité manquante")
        if kind == "time":
            self.hours.add(time.min)
            for key in ("before", "after"):
                if isinstance(bound := config.get(key), time):
                    self.hours.add(bound)
                elif isinstance(bound, str):
                    self.time_entities.add(bound)
        if kind == "sun":
            for key in ("before", "after"):
                if key in options:
                    self.sun_events.add((options[key], options.get(key + "_offset")))
        if kind == "state":
            require(
                config["state"] is not None and config["state"] != [], "État manquant"
            )
            for value in _list(config["state"]):
                if isinstance(value, str) and cv.INPUT_ENTITY_ID.match(value):
                    self.inputs.add((value, None, False))
        if kind == "numeric_state":
            for key in ("above", "below"):
                if isinstance(bound := config.get(key), str):
                    self.inputs.add((bound, None, True))
                elif bound is not None:
                    number(bound)
        if duration:
            require(isinstance(duration, timedelta), "Durée fixe attendue")
            for entity in ids:
                self.durations.add((entity, duration.total_seconds()))
        if template is not None:
            if kind == "numeric_state":
                # Numeric templates receive the current entity as "state". Supply
                # that same binding while HA discovers the template dependencies.
                for entity in ids:
                    source = (
                        "{% set state = states[" + repr(entity) + "] %}"
                        "{% if state is not none %}" + template.template + "{% endif %}"
                    )
                    self.templates.append(TrackTemplate(Template(source, hass), None))
            else:
                self.templates.append(TrackTemplate(template, None))
        for entity in ids:
            self.inputs.add(
                (
                    entity,
                    config.get("attribute"),
                    kind == "numeric_state" and template is None,
                )
            )
        checker = await condition.async_from_config(hass, config)
        if kind not in ("state", "numeric_state", "template", "time", "sun"):
            # Target selectors and integration-specific options can refer to
            # devices, areas or other entities not returned by async_extract_entities.
            self.platforms.append(checker)
            if checker.needs_polling and kind != "zone":
                self.poll = True
        return checker

    def _times(self, get):
        """Arm the same local boundaries as HA's before/after condition."""
        yield from self.hours
        for key in self.time_entities:
            state = get(key)
            if state is None or state.state in MISSING:
                continue
            if state.domain == "input_datetime":
                attrs = state.attributes
                if {"hour", "minute", "second"} <= attrs.keys():
                    yield time(attrs["hour"], attrs["minute"], attrs["second"])
            elif state.domain == "time":
                if at := dt_util.parse_time(state.state):
                    yield at
            elif at := dt_util.parse_datetime(state.state):
                yield dt_util.as_local(at).time()

    async def _listen(self, hass, queue):
        @callback
        def changed(*_):
            for key in self.targets:
                queue(key)

        for checker in self.platforms:
            self._cleanup.callback(await checker.async_track_changes(changed))
        if self.templates:
            tracker = async_track_template_result(hass, self.templates, changed)
            self._cleanup.callback(tracker.async_remove)
        for event, offset in self.sun_events:
            track = async_track_sunrise if event == "sunrise" else async_track_sunset
            self._cleanup.callback(track(hass, changed, offset))

    def _evaluate(self):
        trace_clear()
        return all(check.async_check() for check in self.checks)

    def _matches(self, get):
        # A missing explicit input must not turn a NOT condition into a command.
        try:
            for key, attr, numeric in self.inputs:
                state = get(key)
                if state is None or state.state in MISSING:
                    return None
                value = state.attributes.get(attr) if attr else state.state
                if value in MISSING:
                    return None
                if numeric:
                    number(value)
            return copy_context().run(self._evaluate)
        except HomeAssistantError, ValueError, TypeError, ArithmeticError:
            return None

    def _deadlines(self, now, get_state, deadlines):
        stamp = now.timestamp()
        for hour in self._times(get_state):
            at = datetime.combine(now.date(), hour, now.tzinfo)
            if at.timestamp() <= stamp:
                at = at.replace(fold=1)
            if at.timestamp() <= stamp:
                at += timedelta(days=1)
            deadlines.append(at.timestamp())

        for entity, seconds in self.durations:
            if state := get_state(entity):
                # HA checks a strict elapsed duration.
                due = state.last_changed.timestamp() + seconds + 0.001
                if due > stamp:
                    deadlines.append(due)
        if self.poll:
            deadlines.append((int(stamp) // 60 + 1) * 60)

    def evaluate(self, key, get, now, deadlines):
        """Keep the original transition deadline until the condition changes back."""
        self._deadlines(now, get, deadlines)
        matched = self._matches(get)
        info = {"rule": self.item["name"], "scope": self.scope}
        if matched is None:
            self.active, self.due = False, None
            return (
                Decision("missing_rule_input", **info)
                if self.item.get("required")
                else None
            )
        if matched == self.active:
            self.due = None
        else:
            stamp = now.timestamp()
            if self.due is None:
                delay = "activation" if matched else "deactivation"
                self.due = stamp + self.item.get(delay, 0) * 60
            if stamp >= self.due:
                self.active, self.due = matched, None
            else:
                deadlines.append(self.due)
        if not self.active:
            return None
        target = self.targets[key]
        if target in ("pause", "block_close"):
            return Decision(target, **info)
        return Decision("rule", {"open": 100, "close": 0}.get(target, target), **info)
