from __future__ import annotations
from typing import Callable, Optional

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event

from ..const import DOMAIN
from ..model import PCAData
from ..power import home_entity, meter_ids

class BasePCASensor(SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, data: PCAData):
        self.data = data
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name="Power Consumption Analyser",
            manufacturer="Custom",
        )


class MeterSensor(BasePCASensor):
    """Sensor, der den Hauswert und alle bekannten Zaehler verfolgt."""

    _attr_should_poll = False
    _unsub_states: Optional[Callable[[], None]] = None

    async def async_added_to_hass(self) -> None:
        @callback
        def _meters_changed(_event) -> None:
            self._track()
            self.async_write_ha_state()

        for name in ("meter_linked", "meter_unlinked", "label_meters_changed"):
            self.async_on_remove(self.hass.bus.async_listen(f"{DOMAIN}.{name}", _meters_changed))
        self.async_on_remove(self._untrack)
        self._track()

    @callback
    def _track(self) -> None:
        self._untrack()
        entities = meter_ids(self.data) | {home_entity(self.data)} - {None}

        @callback
        def _state_changed(_event) -> None:
            self.async_write_ha_state()

        self._unsub_states = async_track_state_change_event(self.hass, sorted(entities), _state_changed)

    @callback
    def _untrack(self) -> None:
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None
