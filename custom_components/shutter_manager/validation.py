"""Small YAML boundary. Shared scalar checks adapted from Climate Manager."""

import math
import re


def require(ok, message):
    if not ok:
        raise ValueError(message)


def entity_id(value, domain=None):
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z0-9_]+", value))
        and (not domain or value.startswith(domain + "."))
    )


def number(value):
    """Return a finite value or raise ValueError, including for unavailable sensors."""
    try:
        if not isinstance(value, bool):
            result = float(value)
            if math.isfinite(result):
                return result
    except TypeError, ValueError, OverflowError:
        pass
    raise ValueError("Nombre ou mesure invalide")


DEFAULTS = {
    "contacts": [],
    "contact_delay": 10,
    "open_on_contact": True,
    "start_month": 4,
    "end_month": 9,
    "azimuth_min": 120,
    "azimuth_max": 240,
    "elevation_min": 10,
    "elevation_max": 57,
    "threshold": 26,
    "hysteresis": 0.5,
    "sun_minutes": 20,
    "shade_minutes": 20,
    "position": 30,
    "away_position": 0,
    "manual_duration": "night",
    "observe_only": True,
}


def validate(cover, options):
    """Validate all settings before subscribing to any entity."""
    require(entity_id(cover, "cover"), "Volet invalide")
    require(isinstance(options, dict), "Configuration de volet attendue")
    allowed = {"temperature", "sunlight", "away", "night", "inhibit"}
    require(not options.keys() - DEFAULTS.keys() - allowed, "Option de volet inconnue")
    cfg = {**DEFAULTS, **options}
    for key, domain in (("temperature", "sensor"), ("sunlight", "binary_sensor")):
        require(entity_id(cfg.get(key), domain), f"Capteur invalide ({key})")
    for key in ("away", "night", "inhibit"):
        if key in cfg:
            test = cfg[key]
            require(
                isinstance(test, dict)
                and test.keys() == {"entity_id", "state"}
                and entity_id(test["entity_id"])
                and isinstance(test["state"], str)
                and test["state"].strip()
                and test["state"] not in ("unknown", "unavailable"),
                f"Condition d’état invalide ({key})",
            )
    contacts = cfg["contacts"]
    require(
        isinstance(contacts, list)
        and all(entity_id(c, "binary_sensor") for c in contacts)
        and len(contacts) == len(set(contacts)),
        "Contacts invalides ou dupliqués",
    )
    for key in ("observe_only", "open_on_contact"):
        require(type(cfg[key]) is bool, f"Booléen attendu ({key})")
    duration = cfg["manual_duration"]
    require(
        duration in ("night", "indefinite")
        or (type(duration) is int and 1 <= duration <= 525600),
        "Durée manuelle invalide",
    )
    for key, low, high in (
        ("start_month", 1, 12),
        ("end_month", 1, 12),
        ("position", 0, 99),
        ("away_position", 0, 99),
        ("sun_minutes", 0, 1440),
        ("shade_minutes", 0, 1440),
        ("contact_delay", 0, 1440),
    ):
        require(
            type(cfg[key]) is int and low <= cfg[key] <= high,
            f"Entier hors limites ({key})",
        )
    for key in (
        "threshold",
        "hysteresis",
        "azimuth_min",
        "azimuth_max",
        "elevation_min",
        "elevation_max",
    ):
        require(type(cfg[key]) in (int, float), f"Nombre attendu ({key})")
        cfg[key] = number(cfg[key])
    require(
        0 < cfg["hysteresis"] <= 10 and -50 <= cfg["threshold"] <= 60,
        "Seuil ou hystérésis invalide",
    )
    require(
        -90 <= cfg["elevation_min"] < cfg["elevation_max"] <= 90, "Élévation invalide"
    )
    require(
        0 <= cfg["azimuth_min"] < 360
        and 0 < cfg["azimuth_max"] <= 360
        and cfg["azimuth_min"] != cfg["azimuth_max"],
        "Azimut invalide",
    )
    return cfg
