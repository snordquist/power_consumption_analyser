"""Auswertung einer Messung: vorher - aus - (nachher)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from math import sqrt
from statistics import mean, median, variance
from typing import Dict, List, Optional, Set

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .model import PCAData
from .power import Sample
from .strategies.average import AverageStrategy
from .strategies.base import EffectStrategy, MeasurementWindow
from .strategies.median import MedianStrategy
from .strategies.median_of_means import MedianOfMeansStrategy
from .strategies.trimmed_mean import TrimmedMeanStrategy

SILENT_MIN_W = 5.0
DRIFT_MIN_W = 30.0


@dataclass
class Measurement:
    """Rohdaten einer Messung an einem Stromkreis."""

    circuit_id: str
    before: List[Sample]
    started_at: datetime
    off: List[Sample] = field(default_factory=list)
    after: List[Sample] = field(default_factory=list)
    silent_w: float = 0.0
    ts: str = field(default_factory=lambda: dt_util.utcnow().isoformat())


def get_strategy(data: PCAData) -> EffectStrategy:
    if data.effect_strategy == "trimmed_mean":
        return TrimmedMeanStrategy(trim=data.trim_fraction / 100.0)
    return {
        "median": MedianStrategy(),
        "median_of_means": MedianOfMeansStrategy(),
    }.get(data.effect_strategy, AverageStrategy())


def _center(strategy: EffectStrategy, values: List[float]) -> float:
    """Lageschaetzer der Strategie: Effekt gegen Baseline 0, Vorzeichen gedreht."""
    zero = MeasurementWindow(baseline=0.0, samples=[0.0])
    return -float(strategy.compute(zero, MeasurementWindow(baseline=0.0, samples=values))["effect"])


def _seen(samples: List[Sample]) -> Set[str]:
    return {eid for s in samples for eid, v in s.meters.items() if v is not None}


def meters_on_circuit(data: PCAData, m: Measurement) -> Set[str]:
    """Zaehler, die mit der Sicherung stromlos wurden.

    HA haelt den letzten Wert, bis das Geraet als nicht erreichbar gilt. Ein
    Zaehler, der waehrend der Messung verschwindet, zaehlt deshalb im ganzen
    Aus-Fenster als 0, ebenso jeder fest zugeordnete.
    """
    lost = {
        eid for s in m.off for eid, v in s.meters.items()
        if v is None and eid in _seen(m.before)
    }
    return lost | set(data.energy_meters_by_circuit.get(m.circuit_id, []))


def silent_meters_w(hass: HomeAssistant, data: PCAData, m: Measurement) -> float:
    """Last der Zaehler, die seit dem Abschalten nichts gemeldet haben.

    Haengt einer davon am Kreis, ist der Effekt um hoechstens diesen Betrag zu klein.
    """
    if not m.off:
        return 0.0
    on_circuit = meters_on_circuit(data, m)
    total = 0.0
    for eid, value in m.off[-1].meters.items():
        state = hass.states.get(eid)
        if value and value >= SILENT_MIN_W and eid not in on_circuit and state and state.last_reported < m.started_at:
            total += value
    return total


def evaluate(data: PCAData, m: Measurement) -> dict:
    """Ergebnis als Verlaufseintrag."""
    strategy = get_strategy(data)
    dead = meters_on_circuit(data, m)
    before = [s.untracked() for s in m.before]
    off = [s.untracked(dead) for s in m.off]
    # Nach dem Einschalten melden sich Zaehler erst wieder; bis dahin saehe ihre Last ungemessen aus.
    needed = _seen(m.before)
    after = [s.untracked() for s in m.after if needed <= _seen([s])]

    base_before = _center(strategy, before) if before else None
    base_after = _center(strategy, after) if after else None
    bases = [b for b in (base_before, base_after) if b is not None]
    baseline = mean(bases) if bases else None
    drift = base_after - base_before if len(bases) == 2 else None

    effect = baseline - _center(strategy, off) if off and baseline is not None else 0.0
    uncertainty = _uncertainty(before + after if drift is None else _detrended(before, after), off)
    med = median(off) if off else 0.0
    mad = median([abs(x - med) for x in off]) if off else 0.0

    reason = ""
    if not bases:
        reason = "no_baseline"
    elif len(off) < max(1, data.min_samples):
        reason = f"too_few_samples:{len(off)}<{max(1, data.min_samples)}"
    elif drift is not None and abs(drift) > max(DRIFT_MIN_W, abs(effect)):
        reason = f"drift:{drift:.0f}W"

    clamped = abs(effect) < data.min_effect_w
    return {
        "ts": m.ts,
        "effect": 0.0 if clamped else round(effect, 2),
        "raw_effect": round(effect, 2),
        "uncertainty_w": uncertainty,
        "baseline": _round(baseline),
        "baseline_before": _round(base_before),
        "baseline_after": _round(base_after),
        "drift_w": _round(drift),
        "avg_untracked": round(mean(off), 2) if off else _round(baseline),
        "samples": len(off),
        "samples_before": len(before),
        "samples_after": len(after),
        "meters_on_circuit": sorted(dead & _seen(m.before)),
        "silent_meters_w": round(m.silent_w, 1),
        "duration_s": data.active_duration_s,
        "strategy": strategy.key,
        "clamped": clamped,
        "valid": not reason,
        "reason": reason,
        "median_off": round(med, 2),
        "mad": round(mad, 2),
        "sigma": round(1.4826 * mad, 2),
    }


def _round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 2)


def _detrended(before: List[float], after: List[float]) -> List[float]:
    """Beide Einschaltfenster um ihren Mittelwert bereinigt, damit Drift nicht als Rauschen zaehlt."""
    return [v - mean(w) for w in (before, after) if w for v in w]


def _uncertainty(on: List[float], off: List[float]) -> Optional[float]:
    """Halbe Breite des 95-%-Bereichs aus der Streuung der Fenster."""
    if len(on) < 2 or len(off) < 2:
        return None
    return round(1.96 * sqrt(variance(on) / len(on) + variance(off) / len(off)), 1)


def store_result(data: PCAData, entry: dict, circuit_id: str, *, replace: bool = False) -> None:
    history = data.measure_history.setdefault(circuit_id, [])
    if replace and history and history[-1]["ts"] == entry["ts"]:
        history[-1] = entry
    else:
        history.append(entry)
    del history[: max(0, len(history) - max(1, data.measure_history_max))]
    data.measure_results[circuit_id] = entry["effect"]


def restore_results(data: PCAData, stored: Optional[Dict[str, list]]) -> None:
    for circuit_id, history in (stored or {}).items():
        if history and circuit_id in data.circuits:
            data.measure_history[circuit_id] = list(history)
            data.measure_results[circuit_id] = history[-1].get("effect", 0.0)
