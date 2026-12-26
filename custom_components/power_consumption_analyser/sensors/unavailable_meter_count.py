from __future__ import annotations

from ..const import DOMAIN
from ..power import meter_values
from .base import MeterSensor

class UnavailableMeterCountSensor(MeterSensor):
    _attr_name = "Unavailable Meter Count"

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_unavailable_meter_count"

    @property
    def native_value(self) -> int:
        return sum(value is None for value in meter_values(self.hass, self.data).values())
