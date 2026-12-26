from __future__ import annotations
from typing import Optional

from homeassistant.components.sensor import SensorStateClass

from ..const import DOMAIN

from ..power import home_entity, read_power_w, tracked_power_w
from .base import MeterSensor

class TrackedCoverageSensor(MeterSensor):
    _attr_name = "Tracked Coverage"
    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_tracked_coverage_percent"

    @property
    def native_value(self) -> Optional[float]:
        home = read_power_w(self.hass, home_entity(self.data))
        if home is None:
            return None
        return round(tracked_power_w(self.hass, self.data) / home * 100.0, 2) if home > 0 else 0.0
