"""Zaehler ueber das Label „EnergyMeter“ finden."""
from __future__ import annotations

import logging
from typing import Callable, List, Optional, Set

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, label_registry as lr

from .const import DOMAIN, LABEL_NAME
from .model import PCAData

_LOGGER = logging.getLogger(__name__)
_POWER_UNITS = {"W", "kW", "mW"}


def _find_label_id(hass: HomeAssistant) -> Optional[str]:
    """Name ohne Ruecksicht auf Schreibweise und Trennzeichen vergleichen."""
    for label in lr.async_get(hass).async_list_labels():
        if "".join(ch for ch in label.name.lower() if ch.isalnum()) == LABEL_NAME.lower():
            return label.label_id
    return None


def _is_power(entry: er.RegistryEntry) -> bool:
    return entry.domain == "sensor" and (
        (entry.device_class or entry.original_device_class) == "power"
        or entry.unit_of_measurement in _POWER_UNITS
    )


def _labelled_meters(hass: HomeAssistant, label_id: str) -> Set[str]:
    ent_reg = er.async_get(hass)
    found = {
        e.entity_id for e in er.async_entries_for_label(ent_reg, label_id)
        if e.domain == "sensor" and (_is_power(e) or e.unit_of_measurement is None)
    }
    for device in dr.async_entries_for_label(dr.async_get(hass), label_id):
        power = [e.entity_id for e in er.async_entries_for_device(ent_reg, device.id) if _is_power(e)]
        if len(power) == 1:
            found.update(power)
        elif power and not found.intersection(power):
            # Summe und Phasen eines Dreiphasenzaehlers wuerden sonst doppelt zaehlen.
            _LOGGER.warning(
                "%s hat %d Leistungssensoren; Label „%s“ bitte an den richtigen Sensor statt ans Gerät setzen: %s",
                device.name_by_user or device.name, len(power), LABEL_NAME, ", ".join(sorted(power)),
            )
    return found


@callback
def refresh_label_meters(hass: HomeAssistant, data: PCAData) -> None:
    label_id = _find_label_id(hass)
    new = _labelled_meters(hass, label_id) if label_id else set()
    added, removed = new - data.label_meters, data.label_meters - new
    if added or removed:
        data.label_meters = new
        hass.bus.async_fire(
            f"{DOMAIN}.label_meters_changed", {"added": sorted(added), "removed": sorted(removed)}
        )


@callback
def track_label_meters(hass: HomeAssistant, data: PCAData) -> List[Callable[[], None]]:
    refresh_label_meters(hass, data)

    @callback
    def _changed(event) -> None:
        # Bei Aenderungen nur reagieren, wenn sie die Auswahl beruehren koennen.
        changes = event.data.get("changes")
        relevant = {"labels", "entity_id", "device_id", "device_class", "original_device_class", "unit_of_measurement"}
        if event.data.get("action") == "update" and changes is not None and not relevant.intersection(changes):
            return
        refresh_label_meters(hass, data)

    return [
        hass.bus.async_listen(name, _changed)
        for name in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED, lr.EVENT_LABEL_REGISTRY_UPDATED)
    ]


@callback
def label_meter(hass: HomeAssistant, entity_id: str) -> None:
    """Zugeordneten Zaehler selbst kennzeichnen, nicht sein ganzes Geraet."""
    ent_reg = er.async_get(hass)
    entry = ent_reg.async_get(entity_id)
    if not entry:
        return
    label_id = _find_label_id(hass) or lr.async_get(hass).async_create(LABEL_NAME).label_id
    if label_id not in entry.labels:
        ent_reg.async_update_entity(entity_id, labels=entry.labels | {label_id})
