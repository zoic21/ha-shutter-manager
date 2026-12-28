"""Reject unsafe rule targets at the YAML boundary."""

import probatio as vol
import pytest

from custom_components.shutter_manager import CONFIG_SCHEMA, DOMAIN

KEY = "cover.kitchen"
RULE = {"name": "Absence", "conditions": "{{ is_state('person.alex', 'not_home') }}"}


@pytest.mark.parametrize(
    "options",
    [
        {"target": True},
        {"target": -1},
        {"target": 101},
        {"target": "stop"},
        {"target": 1.5},
        {"target": "close", "conditions": []},
        {"target": 20, "enabled": 1},
        {"target": 20, "required": "true"},
        {"target": 20, "activation": -1},
        {"target": 20, "deactivation": False},
        {"target": 20, "name": " "},
        {"target": 20, "typo": 1},
        {"targets": {KEY: "open"}},
    ],
)
def test_bad_local_rules(options):
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {KEY: {"rules": [{**RULE, **options}]}}})


@pytest.mark.parametrize(
    "options",
    [
        {"targets": {}},
        {"targets": {"cover.unknown": 0}},
        {"targets": {KEY: "30"}},
        {"targets": [KEY]},
        {"target": "open"},
    ],
)
def test_invalid_common_targets(options):
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {KEY: {}, "common_rules": [{**RULE, **options}]}})


@pytest.mark.parametrize(
    "config",
    [
        {"common_rules": []},
        {KEY: {"temperature": "sensor.room"}},
        {KEY: {"sunlight": "binary_sensor.light"}},
    ],
)
def test_partial_configuration(config):
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: config})
