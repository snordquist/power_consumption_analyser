from __future__ import annotations
from typing import Optional

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from ..const import DOMAIN

from ..power import home_entity, meter_values, raw_untracked_w
from .base import MeterSensor

class CalculatedUntrackedPowerSensor(MeterSensor):
    _attr_name = "Untracked Power"
    _attr_native_unit_of_measurement = "W"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_untracked_power"

    @property
    def native_value(self) -> Optional[float]:
        raw = raw_untracked_w(self.hass, self.data)
        return None if raw is None else round(max(0.0, raw), 2)

    @property
    def extra_state_attributes(self) -> dict:
        raw = raw_untracked_w(self.hass, self.data)
        return {
            "raw_w": None if raw is None else round(raw, 2),
            "home_source": home_entity(self.data),
            "unavailable_meters": sorted(
                eid for eid, value in meter_values(self.hass, self.data).items() if value is None
            ),
        }
