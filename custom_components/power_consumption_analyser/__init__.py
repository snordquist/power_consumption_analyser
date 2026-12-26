"""Power Consumption Analyser - custom integration.
Reads unterverteilung.yaml, exposes sensors, and guides through circuit measurements.
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import (
    CONF_BASELINE_SENSORS,
    CONF_SAFE_CIRCUITS,
    CONF_UNTERVERTEILUNG_PATH,
    CONF_UNTRACKED_NUMBER,
    DOMAIN,
    HOME_CONS_KEY,
    OPT_DEFAULT_NOTIFY_SERVICE,
    OPT_DISCARD_FIRST_N,
    OPT_EFFECT_STRATEGY,
    OPT_ENERGY_METERS_MAP,
    OPT_HISTORY_SIZE,
    OPT_MEASURE_DURATION_S,
    OPT_MIN_EFFECT_W,
    OPT_MIN_SAMPLES,
    OPT_PRE_WAIT_S,
    OPT_TRIM_FRACTION,
    PLATFORMS,
    SIGNAL_SETTINGS,
)
from .labels import label_meter, track_label_meters
from .measurement import restore_results
from .model import Circuit, PCAData
from .power import SampleRecorder, home_entity, raw_untracked_w, read_power_w, tracked_power_w
from .services.workflow import Workflow

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = PCAData(hass)

    path = entry.data.get(CONF_UNTERVERTEILUNG_PATH)
    if not path:
        raise ConfigEntryError("unterverteilung_path not configured")
    try:
        content = await hass.async_add_executor_job(_read_yaml, path)
        _parse_distribution(data, content)
    except (OSError, yaml.YAMLError, AttributeError, TypeError) as err:
        raise ConfigEntryError(f"Cannot read {path}: {err}") from err

    data.untracked_number = entry.data.get(CONF_UNTRACKED_NUMBER)
    data.baseline_sensors = dict(entry.data.get(CONF_BASELINE_SENSORS) or {})
    if entry.options.get(HOME_CONS_KEY):
        data.baseline_sensors[HOME_CONS_KEY] = entry.options[HOME_CONS_KEY]
    data.safe_circuits = split_ids(entry.options.get(CONF_SAFE_CIRCUITS, entry.data.get(CONF_SAFE_CIRCUITS)))
    _apply_options_to_data(data, entry)

    # Merge persisted options mapping (UI service-linked meters)
    for meter, cid in entry.options.get(OPT_ENERGY_METERS_MAP, {}).items():
        data.meter_to_circuit[meter] = cid
        linked = data.energy_meters_by_circuit.setdefault(cid, [])
        if meter not in linked:
            linked.append(meter)
    for meter in data.meter_to_circuit:
        label_meter(hass, meter)

    data.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
    restore_results(data, (await data.store.async_load() or {}).get("history"))

    hass.data[DOMAIN] = data
    for unsub in track_label_meters(hass, data):
        entry.async_on_unload(unsub)
    data.recorder = SampleRecorder(hass, data)
    entry.async_on_unload(data.recorder.start())
    data.workflow = Workflow(hass, data)
    data.on_measured = data.workflow.on_measured
    entry.async_on_unload(data.workflow.shutdown)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    register_services(hass, data, entry)
    entry.async_on_unload(entry.add_update_listener(_options_updated))

    async def _on_mobile_action(event) -> None:
        """Knoepfe der Handy-Nachricht steuern den Ablauf."""
        handler = {
            "PCA_FINISH": data.workflow.confirm,
            "PCA_SKIP": data.workflow.skip,
            "PCA_STOP": data.workflow.stop,
            "PCA_RESTART": data.workflow.restart,
        }.get(str(event.data.get("action") or event.data.get("actionName") or "").upper())
        if handler:
            await handler()

    entry.async_on_unload(hass.bus.async_listen("mobile_app_notification_action", _on_mobile_action))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    for service in list(hass.services.async_services_for_domain(DOMAIN)):
        hass.services.async_remove(DOMAIN, service)
    hass.data.pop(DOMAIN, None)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()


def split_ids(value) -> list[str]:
    if isinstance(value, str):
        return [s.strip() for s in value.split(",") if s.strip()]
    return list(value or [])


def _read_yaml(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def _parse_distribution(data: PCAData, content: dict) -> None:
    for device in content.get("protection_devices") or []:
        kind = str(device.get("type", "")).upper()
        if kind not in ("RCD", "RCBO"):
            continue
        label = device.get("label") or device.get("id") or "RCD"
        protects = list(device.get("protects") or [])
        data.rcd_groups.append({"label": label, "id": device.get("id"), "type": kind, "protects": protects})
        if protects:
            known = data.rcd_to_circuits.setdefault(label, [])
            known.extend(cid for cid in protects if cid not in known)
    for c in content.get("circuits") or []:
        cid = c.get("id")
        if not cid:
            continue
        meters = list(c.get("energy_meters") or c.get("meters") or [])
        data.circuits[cid] = Circuit(
            id=cid,
            phase=c.get("phase", ""),
            breaker=c.get("breaker", ""),
            rating=c.get("rating", ""),
            description=c.get("description", ""),
            energy_meters=meters,
        )
        if meters:
            data.energy_meters_by_circuit[cid] = list(meters)
            data.meter_to_circuit.update(dict.fromkeys(meters, cid))

@callback
def register_services(hass: HomeAssistant, data: PCAData, entry: ConfigEntry) -> None:
    async def handle_select_circuit(call: ServiceCall):
        cid = str(call.data.get("circuit_id"))
        session_id = str(call.data.get("session_id", ""))
        if cid not in data.circuits:
            _LOGGER.warning("Unknown circuit_id %s", cid)
            return
        if data.is_safe(cid):
            _LOGGER.warning("Circuit %s is marked safe; cannot select for analysis", cid)
            return
        data.current_circuit = cid
        data.session_id = session_id or data.session_id
        data.step_active = True
        hass.bus.async_fire(
            f"{DOMAIN}.step_selected",
            {
                "session_id": data.session_id,
                "circuit_id": cid,
                "expected_meters": data.energy_meters_by_circuit.get(cid, []),
            },
        )

    async def handle_confirm_off(call: ServiceCall):
        if not data.step_active or not data.current_circuit:
            _LOGGER.warning("No active step to confirm OFF")
            return
        meas = {
            "home_w": read_power_w(hass, home_entity(data)),
            "tracked_w": round(tracked_power_w(hass, data), 2),
            "untracked_w": None,
        }
        untracked = raw_untracked_w(hass, data)
        if untracked is not None:
            meas["untracked_w"] = round(max(0.0, untracked), 2)
        hass.bus.async_fire(
            f"{DOMAIN}.circuit_off_confirmed",
            {
                "session_id": data.session_id,
                "circuit_id": data.current_circuit,
                "measured": meas,
                "expected_meters": data.energy_meters_by_circuit.get(data.current_circuit, []),
            },
        )

    async def handle_confirm_on(call: ServiceCall):
        if not data.current_circuit:
            _LOGGER.warning("No current circuit to restore ON")
            return
        hass.bus.async_fire(
            f"{DOMAIN}.circuit_on_confirmed",
            {
                "session_id": data.session_id,
                "circuit_id": data.current_circuit,
                "expected_meters": data.energy_meters_by_circuit.get(data.current_circuit, []),
            },
        )
        data.step_active = False
        data.current_circuit = None

    async def handle_link_energy_meter(call: ServiceCall):
        """Link an energy meter entity_id to a circuit and label it."""
        entity_id = str(call.data.get("entity_id"))
        circuit_id = str(call.data.get("circuit_id"))
        if circuit_id not in data.circuits:
            _LOGGER.warning("Unknown circuit_id %s", circuit_id)
            return
        data.meter_to_circuit[entity_id] = circuit_id
        data.energy_meters_by_circuit.setdefault(circuit_id, [])
        if entity_id not in data.energy_meters_by_circuit[circuit_id]:
            data.energy_meters_by_circuit[circuit_id].append(entity_id)
        # Persist in options
        opt_map = dict(entry.options.get(OPT_ENERGY_METERS_MAP, {}))
        opt_map[entity_id] = circuit_id
        hass.config_entries.async_update_entry(entry, options={**entry.options, OPT_ENERGY_METERS_MAP: opt_map})
        # Ensure label
        label_meter(hass, entity_id)
        hass.bus.async_fire(
            f"{DOMAIN}.meter_linked",
            {"entity_id": entity_id, "circuit_id": circuit_id},
        )

    async def handle_unlink_energy_meter(call: ServiceCall):
        entity_id = str(call.data.get("entity_id"))
        cid = data.meter_to_circuit.pop(entity_id, None)
        if cid and entity_id in data.energy_meters_by_circuit.get(cid, []):
            data.energy_meters_by_circuit[cid].remove(entity_id)
        opt_map = dict(entry.options.get(OPT_ENERGY_METERS_MAP, {}))
        if entity_id in opt_map:
            del opt_map[entity_id]
            hass.config_entries.async_update_entry(entry, options={**entry.options, OPT_ENERGY_METERS_MAP: opt_map})
        hass.bus.async_fire(
            f"{DOMAIN}.meter_unlinked",
            {"entity_id": entity_id, "circuit_id": cid},
        )

    async def handle_reload(call: ServiceCall):
        """Reload this integration entry or a specific entry_id."""
        entry_id = call.data.get("entry_id")
        target_id = entry_id or entry.entry_id
        hass.async_create_task(hass.config_entries.async_reload(target_id))

    async def handle_workflow_start(call: ServiceCall):
        if data.workflow_active:
            _LOGGER.warning("Workflow already active; stop or restart first")
            return
        # Build queue
        circuits = call.data.get("circuits")
        skip = set(call.data.get("skip_circuits") or [])
        wait_s = int(call.data.get("wait_s") or data.measure_duration_s)
        notify_service = call.data.get("notify_service") or entry.options.get(OPT_DEFAULT_NOTIFY_SERVICE)
        # Determine queue: provided or all except safe and skipped
        if circuits:
            queue = [c for c in circuits if c in data.circuits and c not in data.safe_circuits and c not in skip]
        else:
            queue = [c for c in data.circuits.keys() if c not in data.safe_circuits and c not in skip]
        if not queue:
            persistent_notification.async_create(hass, "Keine geeigneten Stromkreise zum Messen gefunden.", title="PCA Workflow")
            return
        await data.workflow.start(queue, wait_s, notify_service)

    async def handle_set_default_notify(call: ServiceCall):
        """Persist a default notify service used for workflow notifications with actions."""
        svc = call.data.get("notify_service")
        if not svc or not isinstance(svc, str):
            _LOGGER.warning("notify_service missing or invalid")
            return
        hass.config_entries.async_update_entry(entry, options={**entry.options, OPT_DEFAULT_NOTIFY_SERVICE: svc})
        await data.workflow.notify(f"Standard Benachrichtigungsdienst gesetzt: {svc}")

    async def handle_workflow_skip_current(call: ServiceCall):
        await data.workflow.skip()

    async def handle_workflow_stop(call: ServiceCall):
        await data.workflow.stop()

    async def handle_workflow_restart(call: ServiceCall):
        await data.workflow.restart()

    async def handle_workflow_finish_current(call: ServiceCall):
        """„Weiter“: den offenen Schritt bestaetigen bzw. das laufende Fenster beenden."""
        await data.workflow.confirm()

    hass.services.async_register(DOMAIN, "select_circuit", handle_select_circuit)
    hass.services.async_register(DOMAIN, "confirm_off", handle_confirm_off)
    hass.services.async_register(DOMAIN, "confirm_on", handle_confirm_on)
    hass.services.async_register(DOMAIN, "circuit_link_energy_meter", handle_link_energy_meter)
    hass.services.async_register(DOMAIN, "circuit_unlink_energy_meter", handle_unlink_energy_meter)
    hass.services.async_register(DOMAIN, "reload", handle_reload)
    hass.services.async_register(DOMAIN, "start_guided_analysis", handle_workflow_start)
    hass.services.async_register(DOMAIN, "set_default_notify_service", handle_set_default_notify)
    hass.services.async_register(DOMAIN, "workflow_skip_current", handle_workflow_skip_current)
    hass.services.async_register(DOMAIN, "workflow_stop", handle_workflow_stop)
    hass.services.async_register(DOMAIN, "workflow_restart", handle_workflow_restart)
    hass.services.async_register(DOMAIN, "workflow_finish_current", handle_workflow_finish_current)


@callback
def _apply_options_to_data(data: PCAData, entry: ConfigEntry) -> None:
    for option, attribute, low, high in (
        (OPT_MEASURE_DURATION_S, "measure_duration_s", 5, 3600),
        (OPT_HISTORY_SIZE, "measure_history_max", 1, 500),
        (OPT_MIN_EFFECT_W, "min_effect_w", 0, 200),
        (OPT_MIN_SAMPLES, "min_samples", 0, 600),
        (OPT_TRIM_FRACTION, "trim_fraction", 0, 45),
        (OPT_PRE_WAIT_S, "pre_wait_s", 0, 120),
        (OPT_DISCARD_FIRST_N, "discard_first_n", 0, 50),
    ):
        value = entry.options.get(option)
        if value is not None:
            setattr(data, attribute, max(low, min(high, int(value))))
    data.effect_strategy = entry.options.get(OPT_EFFECT_STRATEGY, data.effect_strategy)


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    data: PCAData = hass.data.get(DOMAIN)
    if not data:
        return
    home = entry.options.get(HOME_CONS_KEY) or (entry.data.get(CONF_BASELINE_SENSORS) or {}).get(HOME_CONS_KEY)
    safe = split_ids(entry.options.get(CONF_SAFE_CIRCUITS, entry.data.get(CONF_SAFE_CIRCUITS)))
    if home != home_entity(data) or safe != data.safe_circuits:
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    _apply_options_to_data(data, entry)
    async_dispatcher_send(hass, SIGNAL_SETTINGS)
