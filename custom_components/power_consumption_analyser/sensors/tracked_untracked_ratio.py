from __future__ import annotations
from typing import Optional

from homeassistant.components.sensor import SensorStateClass

from ..const import DOMAIN

from ..power import raw_untracked_w, tracked_power_w
from .base import MeterSensor

class TrackedToUntrackedRatioSensor(MeterSensor):
    _attr_name = "Tracked/Untracked Ratio"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_tracked_untracked_ratio"

    @property
    def native_value(self) -> Optional[float]:
        untracked = raw_untracked_w(self.hass, self.data)
        if untracked is None or untracked <= 0:
            return None
        return round(tracked_power_w(self.hass, self.data) / untracked, 3)
