from __future__ import annotations
from typing import Optional

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from ..const import DOMAIN

from ..power import tracked_power_w
from .base import MeterSensor

class TrackedPowerSumSensor(MeterSensor):
    _attr_name = "Tracked Power Sum"
    _attr_native_unit_of_measurement = "W"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_tracked_power_sum"

    @property
    def native_value(self) -> Optional[float]:
        return round(tracked_power_w(self.hass, self.data), 2)
