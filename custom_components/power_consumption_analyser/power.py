"""Leistungswerte lesen und die nicht erfasste Last berechnen."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_state_report_event
from homeassistant.util import dt as dt_util

from .model import PCAData

_TO_WATT = {None: 1.0, "": 1.0, "W": 1.0, "kW": 1000.0, "mW": 0.001}
_RETENTION = timedelta(hours=1)


def home_entity(data: PCAData) -> Optional[str]:
    return (data.baseline_sensors or {}).get("home_consumption") or None


def meter_ids(data: PCAData) -> Set[str]:
    return set(data.meter_to_circuit) | set(data.label_meters)


def read_power_w(hass: HomeAssistant, entity_id: Optional[str]) -> Optional[float]:
    """Wert in Watt; None, wenn es keinen gueltigen Leistungswert gibt."""
    state = hass.states.get(entity_id) if entity_id else None
    if state is None:
        return None
    factor = _TO_WATT.get(state.attributes.get("unit_of_measurement"))
    try:
        value = float(state.state)
    except ValueError:
        return None
    if factor is None or value != value or value in (float("inf"), float("-inf")):
        return None
    return value * factor


def meter_values(hass: HomeAssistant, data: PCAData) -> Dict[str, Optional[float]]:
    return {eid: read_power_w(hass, eid) for eid in meter_ids(data)}


def tracked_power_w(hass: HomeAssistant, data: PCAData) -> float:
    return sum(v for v in meter_values(hass, data).values() if v is not None)


def raw_untracked_w(hass: HomeAssistant, data: PCAData) -> Optional[float]:
    """Haus minus Zaehler, ungeklemmt. Ohne Hauswert gibt es keine Aussage."""
    home = read_power_w(hass, home_entity(data))
    return None if home is None else home - tracked_power_w(hass, data)


@dataclass(frozen=True)
class Sample:
    ts: datetime
    home: float
    meters: Dict[str, Optional[float]]

    def untracked(self, treat_as_zero: Set[str] = frozenset()) -> float:
        return self.home - sum(v for eid, v in self.meters.items() if v is not None and eid not in treat_as_zero)


class SampleRecorder:
    """Nimmt je Meldung des Hauszaehlers genau eine Stichprobe.

    Meldungen der Einzelzaehler loesen bewusst nichts aus: Sie wuerden einen
    alten Hauswert mehrfach zaehlen und gespraechige Zaehler uebergewichten.
    """

    def __init__(self, hass: HomeAssistant, data: PCAData) -> None:
        self._hass = hass
        self._data = data
        self._samples: deque[Sample] = deque(maxlen=3600)

    @callback
    def start(self) -> Callable[[], None]:
        entity_id = home_entity(self._data)
        if not entity_id:
            return lambda: None
        unsubs = [
            async_track_state_change_event(self._hass, [entity_id], self._on_home),
            async_track_state_report_event(self._hass, [entity_id], self._on_home),
        ]

        @callback
        def _stop() -> None:
            for unsub in unsubs:
                unsub()

        return _stop

    @callback
    def _on_home(self, _event) -> None:
        sample = self.current()
        if sample is None:
            return
        self._samples.append(sample)
        while self._samples and sample.ts - self._samples[0].ts > _RETENTION:
            self._samples.popleft()

    def current(self) -> Optional[Sample]:
        home = read_power_w(self._hass, home_entity(self._data))
        if home is None:
            return None
        return Sample(dt_util.utcnow(), home, meter_values(self._hass, self._data))

    def since(self, start: datetime) -> List[Sample]:
        return [s for s in self._samples if s.ts > start]

    def before_now(self, seconds: float) -> List[Sample]:
        """Stichproben der letzten Sekunden, notfalls der aktuelle Stand."""
        found = self.since(dt_util.utcnow() - timedelta(seconds=seconds))
        if found:
            return found
        now = self.current()
        return [now] if now else []
