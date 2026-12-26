"""Verhalten der Messung: Quelle, Vorher/Aus/Nachher, Ablauf, Persistenz, Entladen."""
from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.helpers import device_registry as dr, entity_registry as er, label_registry as lr
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from custom_components.power_consumption_analyser.const import DOMAIN

HOME = "sensor.home_consumption_now_w"
PLUG = "sensor.kitchen_plug_power"  # laut Beispieldatei auf Kreis 2F7
OTHER = "sensor.other_power"
P = "sensor.power_consumption_analyser_"
W = {"unit_of_measurement": "W", "device_class": "power"}


@pytest.fixture
async def pca(hass, sample_yaml, enable_custom_integrations):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="PCA",
        data={
            "unterverteilung_path": str(sample_yaml),
            "safe_circuits": [],
            "baseline_sensors": {"home_consumption": HOME},
        },
        options={
            "measure_duration_s": 60, "pre_wait_s": 0, "discard_first_n": 0,
            "min_samples": 3, "min_effect_w": 5, "effect_strategy": "average",
        },
    )
    entry.add_to_hass(hass)
    hass.states.async_set(HOME, 500, W)
    hass.states.async_set(PLUG, 100, W)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def feed(hass, freezer, values, step=10):
    """Der Hauszaehler meldet alle `step` Sekunden einen Wert."""
    for v in values:
        freezer.tick(timedelta(seconds=step))
        hass.states.async_set(HOME, v, W)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def switch(hass, action, cid="2f7"):
    await hass.services.async_call("switch", action, {"entity_id": f"switch.measure_circuit_{cid}"}, blocking=True)
    await hass.async_block_till_done()


async def call(hass, service, **data):
    await hass.services.async_call(DOMAIN, service, data, blocking=True)
    await hass.async_block_till_done()


def effect(hass, cid="2f7"):
    return hass.states.get(f"{P}circuit_{cid}_effect")


def progress(hass):
    return hass.states.get(f"{P}workflow_progress").attributes


# --- Werte lesen ---------------------------------------------------------

async def test_kw_meter_is_converted_to_watt(hass, pca):
    hass.states.async_set(PLUG, 0.1, {"unit_of_measurement": "kW"})
    await hass.async_block_till_done()
    assert float(hass.states.get(f"{P}tracked_power_sum").state) == 100
    assert float(hass.states.get(f"{P}untracked_power").state) == 400


async def test_missing_home_value_is_unknown_not_zero(hass, pca):
    hass.states.async_set(HOME, "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(f"{P}untracked_power").state == "unknown"


async def test_negative_rest_is_visible_as_attribute(hass, pca):
    hass.states.async_set(PLUG, 700, W)
    await hass.async_block_till_done()
    st = hass.states.get(f"{P}untracked_power")
    assert float(st.state) == 0 and st.attributes["raw_w"] == -200


# --- Messung -------------------------------------------------------------

async def test_baseline_is_mean_before_start(hass, pca, freezer):
    await feed(hass, freezer, [400, 600, 400, 600, 400, 600])
    await switch(hass, "turn_on")
    hass.states.async_set(PLUG, 0, W)
    await feed(hass, freezer, [300, 300, 300, 300])
    await switch(hass, "turn_off")
    # vorher 500-100 = 400, aus 300-0 = 300
    assert float(effect(hass).state) == pytest.approx(100, abs=1)


async def test_chatty_meter_creates_no_samples(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await switch(hass, "turn_on")
    for v in range(50):
        hass.states.async_set(PLUG, v, W)
    await hass.async_block_till_done()
    await switch(hass, "turn_off")
    assert effect(hass).attributes["samples"] == 0
    assert effect(hass).attributes["valid"] is False


async def test_repeated_equal_home_value_counts_as_sample(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await switch(hass, "turn_on")
    await feed(hass, freezer, [500] * 4)
    await switch(hass, "turn_off")
    assert effect(hass).attributes["samples"] == 4


async def test_meter_dying_late_does_not_distort_result(hass, pca, freezer):
    """Der Zaehler am Kreis haelt den alten Wert, bis HA ihn als weg erkennt."""
    pca_data = hass.data[DOMAIN]
    pca_data.label_meters.add(OTHER)
    hass.states.async_set(OTHER, 150, W)
    await feed(hass, freezer, [500] * 6)          # Rest vorher: 500-100-150 = 250
    await switch(hass, "turn_on", "3f11")          # OTHER haengt an 3F11, 50 W ungemessen
    await feed(hass, freezer, [300, 300, 300])     # Zaehler steht noch auf 150
    hass.states.async_set(OTHER, "unavailable")
    await feed(hass, freezer, [300])
    await switch(hass, "turn_off", "3f11")
    assert float(effect(hass, "3f11").state) == pytest.approx(50, abs=1)


async def test_measurement_extends_until_enough_samples(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await switch(hass, "turn_on")
    await feed(hass, freezer, [400, 400], step=31)  # nach 62 s erst 2 Werte
    assert hass.states.get("switch.measure_circuit_2f7").state == "on"
    await feed(hass, freezer, [400, 400], step=31)
    assert hass.states.get("switch.measure_circuit_2f7").state == "off"
    assert effect(hass).attributes["valid"] is True


async def test_unmeasured_circuit_is_unknown(hass, pca):
    assert effect(hass, "3f11").state == "unknown"


# --- Gefuehrter Ablauf ---------------------------------------------------

async def test_workflow_waits_for_confirmation_and_corrects_drift(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await call(hass, "start_guided_analysis", wait_s=60)
    assert progress(hass)["phase"] == "waiting_off"
    assert "Kitchen" in progress(hass)["instruction"]
    assert hass.states.get(f"{P}measurement_status").state == "idle"

    # Sicherung faellt, bevor bestaetigt wird: darf nicht ins Vorher-Fenster
    hass.states.async_set(PLUG, 0, W)
    await feed(hass, freezer, [350] * 3)
    await call(hass, "workflow_finish_current")    # „Weiter“ = ist aus
    assert progress(hass)["phase"] == "measuring"
    await feed(hass, freezer, [350] * 7)
    assert progress(hass)["phase"] == "waiting_on"
    assert "EIN" in progress(hass)["instruction"]
    assert float(effect(hass).state) == pytest.approx(50, abs=1)

    # Danach liegt das Haus 40 W hoeher: Vorher 400, Nachher 440, Aus 350
    hass.states.async_set(PLUG, 100, W)
    await call(hass, "workflow_finish_current")    # ist wieder an
    assert progress(hass)["phase"] == "restoring"
    await feed(hass, freezer, [540] * 7)
    assert float(effect(hass).state) == pytest.approx(70, abs=1)
    assert effect(hass).attributes["last"]["drift_w"] == pytest.approx(40, abs=1)
    assert progress(hass)["done"] == ["2F7"]
    assert progress(hass)["current"] == "3F11"
    assert progress(hass)["phase"] == "waiting_off"


async def test_large_drift_marks_result_invalid(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await call(hass, "start_guided_analysis", wait_s=60)
    await call(hass, "workflow_finish_current")
    hass.states.async_set(PLUG, 0, W)
    await feed(hass, freezer, [350] * 7)
    hass.states.async_set(PLUG, 100, W)
    await call(hass, "workflow_finish_current")
    await feed(hass, freezer, [2500] * 7)
    assert effect(hass).attributes["valid"] is False
    assert effect(hass).attributes["reason"].startswith("drift")


async def test_skip_moves_exactly_one_step(hass, pca, freezer):
    await call(hass, "start_guided_analysis")
    await call(hass, "workflow_skip_current")
    assert progress(hass)["current"] == "3F11"


async def test_skip_while_off_asks_to_switch_on_again(hass, pca, freezer):
    await call(hass, "start_guided_analysis")
    await call(hass, "workflow_finish_current")
    await call(hass, "workflow_skip_current")
    assert progress(hass)["phase"] == "waiting_on"
    assert effect(hass).state == "unknown"
    await call(hass, "workflow_finish_current")
    assert progress(hass)["current"] == "3F11"
    assert progress(hass)["phase"] == "waiting_off"


async def test_restart_works_after_the_end(hass, pca):
    await call(hass, "start_guided_analysis", circuits=["3F11"])
    await call(hass, "workflow_skip_current")
    assert hass.states.get(f"{P}workflow_progress").state == "idle"
    await call(hass, "workflow_restart")
    assert progress(hass)["queue"] == ["3F11"]
    assert progress(hass)["phase"] == "waiting_off"


async def test_stop_clears_everything(hass, pca):
    await call(hass, "start_guided_analysis")
    await call(hass, "workflow_finish_current")
    await call(hass, "workflow_stop")
    assert hass.states.get(f"{P}workflow_progress").state == "idle"
    assert hass.states.get(f"{P}measurement_status").state == "idle"
    assert hass.states.get("switch.measure_circuit_2f7").state == "off"


async def test_renamed_switch_does_not_break_workflow(hass, pca):
    er.async_get(hass).async_update_entity("switch.measure_circuit_2f7", new_entity_id="switch.anders")
    await hass.async_block_till_done()
    await call(hass, "start_guided_analysis")
    await call(hass, "workflow_finish_current")
    assert hass.states.get("switch.anders").state == "on"


# --- Lebenszyklus --------------------------------------------------------

async def test_results_survive_reload_and_nothing_doubles(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await switch(hass, "turn_on")
    hass.states.async_set(PLUG, 0, W)
    await feed(hass, freezer, [300] * 4)
    await switch(hass, "turn_off")
    before = effect(hass).state
    listeners = hass.bus.async_listeners()

    assert await hass.config_entries.async_reload(pca.entry_id)
    await hass.async_block_till_done()
    assert effect(hass).state == before
    assert effect(hass).attributes["history_size"] == 1
    after = hass.bus.async_listeners()
    for ev in ("entity_registry_updated", "device_registry_updated", "mobile_app_notification_action"):
        assert after.get(ev, 0) == listeners.get(ev, 0), ev


async def test_unload_removes_services(hass, pca):
    assert await hass.config_entries.async_unload(pca.entry_id)
    await hass.async_block_till_done()
    assert not hass.services.async_services().get(DOMAIN)


async def test_reset_clears_effect_sensor(hass, pca, freezer):
    await feed(hass, freezer, [500] * 6)
    await switch(hass, "turn_on")
    await feed(hass, freezer, [300] * 4)
    await switch(hass, "turn_off")
    assert effect(hass).state != "unknown"
    await hass.services.async_call("button", "press", {"entity_id": "button.reset_values"}, blocking=True)
    await hass.async_block_till_done()
    assert effect(hass).state == "unknown"


# --- Einstellungen -------------------------------------------------------

async def test_options_flow_changes_home_source(hass, pca):
    hass.states.async_set("sensor.hausverbrauch_schnell", 900, W)
    flow = await hass.config_entries.options.async_init(pca.entry_id)
    assert flow["type"] == "form"
    res = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {"home_consumption": "sensor.hausverbrauch_schnell", "safe_circuits": "3F11", "trim_fraction": 0},
    )
    assert res["type"] == "create_entry"
    await hass.async_block_till_done()
    assert float(hass.states.get(f"{P}untracked_power").state) == 800
    data = hass.data[DOMAIN]
    assert data.safe_circuits == ["3F11"] and data.trim_fraction == 0


async def test_config_flow_uses_selected_source(hass, sample_yaml, enable_custom_integrations):
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    res = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"unterverteilung_path": str(sample_yaml), "home_consumption": "sensor.x"}
    )
    assert res["data"]["baseline_sensors"]["home_consumption"] == "sensor.x"


# --- Labels --------------------------------------------------------------

def _device(hass, entry, sensors):
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("t", "1")})
    reg = er.async_get(hass)
    for name, cls, unit in sensors:
        reg.async_get_or_create(
            "sensor", "t", name, suggested_object_id=name, device_id=dev.id,
            original_device_class=cls, unit_of_measurement=unit,
        )
    label = lr.async_get(hass).async_get_label_by_name("EnergyMeter") or lr.async_get(hass).async_create("EnergyMeter")
    dr.async_get(hass).async_update_device(dev.id, labels={label.label_id})
    return dev


async def test_device_label_adds_only_power_sensor(hass, pca):
    dev = _device(hass, pca, [("m_power", "power", "W"), ("m_volt", "voltage", "V"), ("m_kwh", "energy", "kWh")])
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].label_meters == {"sensor.m_power"}
    dr.async_get(hass).async_update_device(dev.id, labels=set())
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].label_meters == set()


async def test_device_with_several_power_sensors_is_not_counted_twice(hass, pca):
    _device(hass, pca, [("em_total", "power", "W"), ("em_a", "power", "W"), ("em_b", "power", "W")])
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].label_meters == set()


async def test_strategy_change_in_options_reaches_entities(hass, pca):
    hass.config_entries.async_update_entry(pca, options={**pca.options, "effect_strategy": "median"})
    await hass.async_block_till_done()
    assert hass.states.get(f"{P}selected_strategy").state == "Median"


@pytest.mark.parametrize("name", ["mobile_app_x", "notify.mobile_app_x"])
async def test_phone_notification_drives_workflow(hass, pca, name):
    calls = async_mock_service(hass, "notify", "mobile_app_x")
    await call(hass, "start_guided_analysis", notify_service=name)
    assert "Kitchen" in calls[-1].data["message"]
    assert calls[-1].data["data"]["actions"][0]["action"] == "PCA_FINISH"
    hass.bus.async_fire("mobile_app_notification_action", {"action": "PCA_FINISH"})
    await hass.async_block_till_done()
    assert progress(hass)["phase"] == "measuring"


async def test_entity_ids_stay_the_same_across_ha_versions(hass, pca):
    """Dashboards verlassen sich auf diese IDs; HA leitet sie je nach Version anders ab."""
    for eid in (
        "switch.measure_circuit_2f7", "button.start_measure_2f7", "button.start_workflow",
        "button.stop_workflow", "button.reset_values",
        "select.power_consumption_analyser_effect_strategy",
        "number.power_consumption_analyser_measure_duration", "number.power_consumption_analyser_min_samples",
        f"{P}countdown", f"{P}circuit_2f7_effect",
    ):
        assert hass.states.get(eid), eid
