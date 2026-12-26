"""Gefuehrter Ablauf, je Stromkreis:

waiting_off -> measuring -> waiting_on -> restoring -> naechster Kreis

„Weiter“ (workflow_finish_current) bestaetigt immer den gerade offenen Schritt.
Das Vorher-Fenster endet, wenn die Aufforderung erscheint. So kann eine schnell
geschaltete Sicherung den Vergleichswert nicht verfaelschen.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from ..const import SIGNAL_MEASURE, SIGNAL_WORKFLOW
from ..measurement import Measurement, evaluate, store_result
from ..model import PCAData

IDLE, WAITING_OFF, MEASURING, WAITING_ON, RESTORING = "idle", "waiting_off", "measuring", "waiting_on", "restoring"

_NEXT = "PCA_FINISH"
_SKIP = {"action": "PCA_SKIP", "title": "Überspringen"}
_STOP = {"action": "PCA_STOP", "title": "Stopp"}
_RESTART = {"action": "PCA_RESTART", "title": "Neu starten"}


class Workflow:
    def __init__(self, hass: HomeAssistant, data: PCAData) -> None:
        self.hass = hass
        self.data = data
        self._before: list = []
        self._measurement: Optional[Measurement] = None
        self._restored_at = None
        self._unsub_timer = None
        self._last: Optional[dict] = None

    @property
    def current(self) -> Optional[str]:
        queue = self.data.workflow_queue
        return queue[self.data.workflow_index] if self.data.workflow_index < len(queue) else None

    async def start(self, queue: List[str], wait_s: int, notify_service: Optional[str]) -> None:
        self._last = {"queue": list(queue), "wait_s": wait_s, "notify_service": notify_service}
        self.data.workflow_active = True
        self.data.workflow_queue = list(queue)
        self.data.workflow_index = 0
        self.data.workflow_wait_s = max(5, min(3600, wait_s))
        self.data.workflow_notify_service = notify_service
        await self._ask_off()

    async def restart(self) -> None:
        if not self._last:
            return
        self._abort_measurement()
        await self.start(**self._last)

    async def confirm(self) -> None:
        phase = self.data.workflow_phase
        if phase == WAITING_OFF:
            if self.data.measure_switches[self.current].begin(self._before):
                self._set_phase(MEASURING, "Messung läuft, Stromkreis {c} bleibt AUS.",
                                self.data.pre_wait_s + self.data.active_duration_s)
            else:
                await self.notify("Es läuft schon eine andere Messung. Bitte zuerst beenden.")
        elif phase == MEASURING:
            await self.data.measure_switches[self.current].finish()
        elif phase == WAITING_ON:
            if self._measurement is None:  # uebersprungen, es gibt nichts zu vergleichen
                await self._advance()
                return
            self._restored_at = dt_util.utcnow()
            seconds = self.data.pre_wait_s + self.data.active_duration_s
            self._set_phase(RESTORING, "Vergleichsmessung läuft, Stromkreis {c} bleibt AN.", seconds)
            self._unsub_timer = async_call_later(self.hass, seconds, self._on_restored)
        elif phase == RESTORING:
            await self._on_restored(None)

    async def on_measured(self, measurement: Measurement) -> None:
        if self.data.workflow_phase != MEASURING or measurement.circuit_id != self.current:
            return
        self._measurement = measurement
        await self._ask_on(self._result_text(measurement.circuit_id) + " ")

    async def skip(self) -> None:
        phase = self.data.workflow_phase
        if phase == MEASURING:
            # Die Sicherung ist aus: erst wieder einschalten lassen.
            self._abort_measurement()
            self._measurement = None
            await self._ask_on("Übersprungen. ")
        elif phase != IDLE:
            await self._advance()

    async def stop(self) -> None:
        if not self.data.workflow_active:
            return
        off = self.current if self.data.workflow_phase in (MEASURING, WAITING_ON) else None
        self._abort_measurement()
        hint = f" Schalte {self.label(off)} wieder EIN." if off else ""
        await self._end(f"Ablauf abgebrochen.{hint}")

    @callback
    def shutdown(self) -> None:
        self._cancel_timer()

    def label(self, circuit_id: str) -> str:
        description = self.data.circuits[circuit_id].description
        return f"{circuit_id} ({description})" if description else circuit_id

    async def notify(self, message: str, actions: Optional[List[Dict[str, str]]] = None) -> None:
        title = "Stromkreis-Analyse"
        persistent_notification.async_create(
            self.hass, message, title=title, notification_id=self.data.workflow_notification_id
        )
        service = (self.data.workflow_notify_service or "").removeprefix("notify.")
        if service and self.hass.services.has_service("notify", service):
            extra: Dict[str, object] = {"tag": self.data.workflow_notification_id}
            if actions:
                extra["actions"] = actions
            await self.hass.services.async_call(
                "notify", service, {"message": message, "title": title, "data": extra}, blocking=False
            )

    # -- Schritte ---------------------------------------------------------

    async def _ask_off(self) -> None:
        self._measurement = None
        self._before = self.data.recorder.before_now(self.data.active_duration_s)
        self._set_phase(WAITING_OFF, "Schalte Stromkreis {c} AUS und tippe dann auf „Weiter“.")
        await self.notify(self.data.workflow_instruction, [{"action": _NEXT, "title": "Ist aus"}, _SKIP, _STOP])

    async def _ask_on(self, prefix: str) -> None:
        self._set_phase(WAITING_ON, "Schalte Stromkreis {c} wieder EIN und tippe dann auf „Weiter“.")
        await self.notify(prefix + self.data.workflow_instruction, [{"action": _NEXT, "title": "Ist an"}, _STOP])

    async def _on_restored(self, _now) -> None:
        self._cancel_timer()
        measurement = self._measurement
        start = self._restored_at
        measurement.after = [
            s for s in self.data.recorder.since(start)
            if (s.ts - start).total_seconds() > self.data.pre_wait_s
        ]
        store_result(self.data, evaluate(self.data, measurement), measurement.circuit_id, replace=True)
        async_dispatcher_send(self.hass, SIGNAL_MEASURE)
        await self.data.async_save()
        await self._advance()

    async def _advance(self) -> None:
        self._cancel_timer()
        self.data.workflow_index += 1
        if self.current is None:
            await self._end("Alle Stromkreise gemessen.")
        else:
            await self._ask_off()

    async def _end(self, message: str) -> None:
        self._cancel_timer()
        await self.notify(message, [_RESTART])
        self._measurement = None
        self.data.workflow_active = False
        self.data.workflow_queue = []
        self.data.workflow_index = 0
        self.data.workflow_wait_s = 0
        self.data.workflow_notify_service = None
        self._set_phase(IDLE, "")

    def _result_text(self, circuit_id: str) -> str:
        result = self.data.measure_history[circuit_id][-1]
        text = f"{self.label(circuit_id)}: {result['raw_effect']:.0f} W nicht erfasst"
        if result["uncertainty_w"] is not None:
            text += f" (± {result['uncertainty_w']:.0f} W)"
        return text + ("." if result["valid"] else f", unsicher: {result['reason']}.")

    @callback
    def _set_phase(self, phase: str, instruction: str, seconds: float = 0) -> None:
        self.data.workflow_phase = phase
        self.data.workflow_instruction = (
            instruction.replace("{c}", self.label(self.current)) if self.current else instruction
        )
        self.data.workflow_step_started_at = dt_util.utcnow() if seconds else None
        self.data.workflow_step_seconds = seconds
        async_dispatcher_send(self.hass, SIGNAL_WORKFLOW)

    @callback
    def _abort_measurement(self) -> None:
        self._cancel_timer()
        if self.current and self.data.workflow_phase == MEASURING:
            self.data.measure_switches[self.current].abort()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
