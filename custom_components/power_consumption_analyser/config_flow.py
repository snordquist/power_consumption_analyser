from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BASELINE_SENSORS,
    CONF_SAFE_CIRCUITS,
    CONF_UNTERVERTEILUNG_PATH,
    CONF_UNTRACKED_NUMBER,
    DOMAIN,
    HOME_CONS_KEY,
    OPT_DISCARD_FIRST_N,
    OPT_EFFECT_STRATEGY,
    OPT_HISTORY_SIZE,
    OPT_MEASURE_DURATION_S,
    OPT_MIN_EFFECT_W,
    OPT_MIN_SAMPLES,
    OPT_PRE_WAIT_S,
    OPT_TRIM_FRACTION,
)
from .model import PCAData

GRID_POWER_KEY = "grid_power"
TRACKED_SUM_KEY = "tracked_power_sum"

_STRATEGY_KEYS = ["average", "median", "trimmed_mean", "median_of_means"]
_POWER_SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class="power"))


def _split(value: str) -> list[str]:
    return [s.strip() for s in (value or "").split(",") if s.strip()]


class PCAConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> OptionsFlowHandler:
        return OptionsFlowHandler()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            data = dict(user_input)
            data[CONF_SAFE_CIRCUITS] = _split(data.get(CONF_SAFE_CIRCUITS, ""))
            data[CONF_BASELINE_SENSORS] = {
                key: data.pop(key)
                for key in (HOME_CONS_KEY, GRID_POWER_KEY, TRACKED_SUM_KEY)
                if data.get(key)
            }
            return self.async_create_entry(title="Power Consumption Analyser", data=data)

        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required(CONF_UNTERVERTEILUNG_PATH): str,
            vol.Required(HOME_CONS_KEY): _POWER_SENSOR,
            vol.Optional(CONF_SAFE_CIRCUITS, default=""): str,  # comma-separated IDs
            vol.Optional(CONF_UNTRACKED_NUMBER, default="number.stromberbrauch_nicht_erfasst"): str,
            vol.Optional(GRID_POWER_KEY): str,
            vol.Optional(TRACKED_SUM_KEY): str,
        }))


class OptionsFlowHandler(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        entry = self.config_entry
        if user_input is not None:
            options = {**entry.options, **user_input}
            if CONF_SAFE_CIRCUITS in user_input:
                options[CONF_SAFE_CIRCUITS] = _split(user_input[CONF_SAFE_CIRCUITS])
            return self.async_create_entry(data=options)

        defaults = PCAData(self.hass)
        opts = entry.options
        home = opts.get(HOME_CONS_KEY) or (entry.data.get(CONF_BASELINE_SENSORS) or {}).get(HOME_CONS_KEY)
        safe = opts.get(CONF_SAFE_CIRCUITS, entry.data.get(CONF_SAFE_CIRCUITS)) or []

        def number(key: str, attribute: str, low: int, high: int) -> dict:
            return {
                vol.Optional(key, default=opts.get(key, getattr(defaults, attribute))):
                    vol.All(vol.Coerce(int), vol.Range(min=low, max=high))
            }

        return self.async_show_form(step_id="init", data_schema=vol.Schema({
            vol.Required(HOME_CONS_KEY, default=home or vol.UNDEFINED): _POWER_SENSOR,
            vol.Optional(CONF_SAFE_CIRCUITS, default=safe if isinstance(safe, str) else ", ".join(safe)): str,
            **number(OPT_MEASURE_DURATION_S, "measure_duration_s", 5, 3600),
            **number(OPT_PRE_WAIT_S, "pre_wait_s", 0, 120),
            **number(OPT_DISCARD_FIRST_N, "discard_first_n", 0, 50),
            **number(OPT_MIN_SAMPLES, "min_samples", 0, 600),
            **number(OPT_MIN_EFFECT_W, "min_effect_w", 0, 200),
            vol.Optional(OPT_EFFECT_STRATEGY, default=opts.get(OPT_EFFECT_STRATEGY, defaults.effect_strategy)):
                vol.In(_STRATEGY_KEYS),
            **number(OPT_TRIM_FRACTION, "trim_fraction", 0, 45),
            **number(OPT_HISTORY_SIZE, "measure_history_max", 1, 500),
        }))
