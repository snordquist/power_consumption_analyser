from __future__ import annotations

from datetime import timedelta
from typing import Callable, List, Optional

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_MEASURE
from .measurement import Measurement, evaluate, silent_meters_w, store_result
from .model import PCAData
from .power import Sample

MAX_EXTENSIONS = 2


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities):
    data: PCAData = hass.data[DOMAIN]
    data.measure_switches = {cid: CircuitMeasureSwitch(data, cid) for cid in data.circuits}
    async_add_entities(data.measure_switches.values())


class CircuitMeasureSwitch(SwitchEntity):
    """Ein = Messung laeuft. Der Vergleichswert stammt aus der Zeit vor dem Start."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(self, data: PCAData, circuit_id: str):
        self.data = data
        self._circuit_id = circuit_id
        self._attr_is_on = False
        self._attr_name = f"Measure Circuit {circuit_id}"
        self._attr_unique_id = f"{DOMAIN}_measure_{circuit_id.lower()}"
        self.entity_id = f"switch.measure_circuit_{circuit_id.lower()}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name="Power Consumption Analyser",
            manufacturer="Custom",
        )
        self._measurement: Optional[Measurement] = None
        self._unsub_timer: Optional[Callable[[], None]] = None
        self._extensions = 0


    async def async_turn_on(self, **kwargs) -> None:
        self.begin()

    async def async_turn_off(self, **kwargs) -> None:
        await self.finish()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_timer()

    @callback
    def begin(self, before: Optional[List[Sample]] = None) -> bool:
        if self._attr_is_on or self.data.measuring_circuit:
            return False
        if before is None:
            before = self.data.recorder.before_now(self.data.active_duration_s)
        self._measurement = Measurement(self._circuit_id, before, dt_util.utcnow())
        self._extensions = 0
        self._attr_is_on = True
        self.data.measuring_circuit = self._circuit_id
        self._arm(self.data.pre_wait_s + self.data.active_duration_s)
        self.hass.bus.async_fire(
            f"{DOMAIN}.measurement_started",
            {"circuit_id": self._circuit_id, "duration_s": self.data.active_duration_s},
        )
        async_dispatcher_send(self.hass, SIGNAL_MEASURE)
        self.async_write_ha_state()
        return True

    @callback
    def abort(self) -> None:
        """Messung verwerfen, ohne ein Ergebnis zu speichern."""
        if self._attr_is_on:
            self._stop()

    async def finish(self) -> None:
        if not self._attr_is_on or self._measurement is None:
            return
        measurement = self._measurement
        measurement.off = self._off_samples()
        measurement.silent_w = silent_meters_w(self.hass, self.data, measurement)
        result = evaluate(self.data, measurement)
        store_result(self.data, result, self._circuit_id)
        self._stop()
        self.hass.bus.async_fire(
            f"{DOMAIN}.measure_finished",
            {"circuit_id": self._circuit_id}
            | {k: result[k] for k in ("baseline", "avg_untracked", "effect", "samples", "valid")},
        )
        await self.data.async_save()
        if self.data.on_measured:
            await self.data.on_measured(measurement)

    def _off_samples(self) -> List[Sample]:
        start = self._measurement.started_at + timedelta(seconds=self.data.pre_wait_s)
        return self.data.recorder.since(start)[self.data.discard_first_n:]

    @callback
    def _arm(self, seconds: float) -> None:
        self._unsub_timer = async_call_later(self.hass, seconds, self._on_timer)

    async def _on_timer(self, _now) -> None:
        self._unsub_timer = None
        # Langsame Hausquelle: lieber laenger messen als aus zwei Werten schliessen.
        if len(self._off_samples()) < self.data.min_samples and self._extensions < MAX_EXTENSIONS:
            self._extensions += 1
            self._arm(self.data.active_duration_s)
            return
        await self.finish()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _stop(self) -> None:
        self._cancel_timer()
        self._measurement = None
        self._attr_is_on = False
        self.data.measuring_circuit = None
        async_dispatcher_send(self.hass, SIGNAL_MEASURE)
        self.async_write_ha_state()
