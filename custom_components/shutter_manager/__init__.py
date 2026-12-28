"""Event-driven rules and solar protection for existing Home Assistant covers."""

import probatio as vol
from homeassistant.core import SupportsResponse, callback
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store

from .controller import Controller
from .validation import validate, validate_rules

DOMAIN = "shutter_manager"


def _shutters(items):
    if not isinstance(items, dict) or not items.keys() - {"common_rules"}:
        raise vol.Invalid("Au moins un volet est nécessaire")
    try:
        shutters = {
            key: validate(key, options)
            for key, options in items.items()
            if key != "common_rules"
        }
        common = items.get("common_rules", [])
        validate_rules(common, shutters)
        return {**shutters, "common_rules": common}
    except ValueError as exc:
        raise vol.Invalid(str(exc)) from exc


CONFIG_SCHEMA = vol.Schema({vol.Required(DOMAIN): _shutters}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass, config):
    store = Store(hass, 1, DOMAIN, atomic_writes=True)
    shutters = config[DOMAIN].copy()
    common = shutters.pop("common_rules")
    controller = Controller(hass, shutters, store, await store.async_load() or {})
    await controller.async_start(common)
    hass.data[DOMAIN] = controller

    async def status(call):
        return dict(controller.status)

    @callback
    def set_auto(call):
        controller.set_auto(call.data["cover"], call.data["enabled"])

    async_register_admin_service(
        hass, DOMAIN, "status", status, supports_response=SupportsResponse.ONLY
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "set_auto",
        set_auto,
        vol.Schema(
            {
                vol.Required("cover"): vol.In(shutters),
                vol.Required("enabled"): bool,
            }
        ),
    )
    return True
