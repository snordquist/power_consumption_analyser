import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, label_registry as lr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.power_consumption_analyser import DOMAIN


@pytest.mark.asyncio
async def test_entity_label_tracking_add_remove(hass: HomeAssistant, sample_yaml, enable_custom_integrations):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "unterverteilung_path": str(sample_yaml),
            "baseline_sensors": {"home_consumption": "sensor.home_consumption_now_w"},
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    label = lr.async_get(hass).async_create("Energy Meter").label_id

    def count():
        return int(hass.states.get("sensor.power_consumption_analyser_label_meter_count").state)

    # Leistungssensor zaehlt, ein kWh-Sensor mit demselben Label nicht
    for name, unit in (("labeled_power", "W"), ("labeled_energy", "kWh")):
        reg.async_get_or_create("sensor", "t", name, suggested_object_id=name, unit_of_measurement=unit)
        reg.async_update_entity(f"sensor.{name}", labels={label})
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].label_meters == {"sensor.labeled_power"}
    assert count() == 1

    reg.async_update_entity("sensor.labeled_power", labels=set())
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].label_meters == set()
    assert count() == 0
