from __future__ import annotations
from typing import Optional
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from ..const import DOMAIN, SIGNAL_MEASURE
from ..model import PCAData
from .base import BasePCASensor

class CircuitEffectSensor(BasePCASensor):
    _attr_native_unit_of_measurement = "W"
    _attr_device_class = SensorDeviceClass.POWER

    def __init__(self, data: PCAData, circuit_id: str):
        super().__init__(data)
        self._circuit_id = circuit_id
        self._attr_name = f"Circuit {circuit_id} Effect"

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_circuit_{self._circuit_id.lower()}_effect"

    @property
    def native_value(self) -> Optional[float]:
        value = self.data.measure_results.get(self._circuit_id)
        return None if value is None else round(value, 2)

    @property
    def extra_state_attributes(self) -> dict:
        history = self.data.measure_history.get(self._circuit_id, [])
        last = history[-1] if history else {}
        effects = [h.get("effect", 0.0) for h in history if h.get("valid", True)]
        return {
            "description": self.data.circuits[self._circuit_id].description,
            "history_size": len(history),
            "history_max": self.data.measure_history_max,
            "avg_effect": round(sum(effects) / len(effects), 2) if effects else None,
            "min_effect": min(effects) if effects else None,
            "max_effect": max(effects) if effects else None,
            "last": last or None,
        } | {
            key: last.get(key)
            for key in ("valid", "reason", "clamped", "uncertainty_w", "samples", "median_off", "mad", "sigma",
                        "meters_on_circuit", "silent_meters_w")
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_MEASURE, self.async_write_ha_state)
        )
