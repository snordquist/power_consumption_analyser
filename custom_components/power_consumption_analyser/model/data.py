from __future__ import annotations
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set
from dataclasses import dataclass, field
from datetime import datetime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import DOMAIN

@dataclass
class Circuit:
    id: str
    phase: str = ""
    breaker: str = ""
    rating: str = ""
    description: str = ""
    energy_meters: List[str] = field(default_factory=list)

class PCAData:
    def __init__(self, hass: HomeAssistant):
        self.hass = hass
        self.circuits: Dict[str, Circuit] = {}
        self.safe_circuits: List[str] = []
        self.session_id: Optional[str] = None
        self.current_circuit: Optional[str] = None
        self.step_active: bool = False
        self.untracked_number: Optional[str] = None
        self.baseline_sensors: Dict[str, str] = {}
        # energy meter mappings
        self.energy_meters_by_circuit: Dict[str, List[str]] = {}
        self.meter_to_circuit: Dict[str, str] = {}
        # Zaehler mit dem Label „EnergyMeter“
        self.label_meters: Set[str] = set()
        # Ergebnisse
        self.measure_results: Dict[str, float] = {}
        self.measure_history: Dict[str, List[dict]] = {}
        self.measure_history_max: int = 50
        self.store: Optional[Store] = None
        # Einstellungen der Messung
        self.measure_duration_s: int = 60
        self.min_effect_w: int = 20
        self.min_samples: int = 5
        self.trim_fraction: int = 20  # Prozent, nur Trimmed Mean (0-45)
        self.pre_wait_s: int = 15
        self.discard_first_n: int = 0
        self.effect_strategy: str = "average"
        # Laufende Messung
        self.recorder: Any = None
        self.measure_switches: Dict[str, Any] = {}
        self.measuring_circuit: Optional[str] = None
        self.on_measured: Optional[Callable[[Any], Awaitable[None]]] = None
        # Gefuehrter Ablauf
        self.workflow: Any = None
        self.workflow_active: bool = False
        self.workflow_phase: str = "idle"
        self.workflow_instruction: str = ""
        self.workflow_queue: List[str] = []
        self.workflow_index: int = 0
        self.workflow_wait_s: int = 0
        self.workflow_step_started_at: Optional[datetime] = None
        self.workflow_step_seconds: float = 0
        self.workflow_notify_service: Optional[str] = None
        self.workflow_notification_id: str = f"{DOMAIN}_workflow"
        # RCD layout/grouping parsed from unterverteilung.yaml
        self.rcd_groups: List[Dict[str, object]] = []
        self.rcd_to_circuits: Dict[str, List[str]] = {}

    def is_safe(self, cid: str) -> bool:
        return cid in self.safe_circuits

    @property
    def active_duration_s(self) -> int:
        """Dauer eines Messfensters; der Ablauf kann eine eigene vorgeben."""
        return self.workflow_wait_s if self.workflow_active else self.measure_duration_s

    async def async_save(self) -> None:
        if self.store:
            await self.store.async_save({"history": self.measure_history})
