from __future__ import annotations

from typing import List

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN, SIGNAL_MEASURE
from .model import PCAData

async def async_setup_entry(hass, entry, async_add_entities):
    data: PCAData = hass.data[DOMAIN]
    entities: List[ButtonEntity] = []
    # Global device-level buttons
    entities.append(StartWorkflowButton(data))
    entities.append(StopWorkflowButton(data))
    entities.append(ResetValuesButton(data))
    # Per-circuit buttons
    for cid in data.circuits.keys():
        entities.append(StartMeasureButton(data, cid))
    async_add_entities(entities)

class _BaseDeviceButton(ButtonEntity):
    _attr_has_entity_name = False
    def __init__(self, data: PCAData):
        self.data = data
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name="Power Consumption Analyser",
            manufacturer="Custom",
        )

class StartWorkflowButton(_BaseDeviceButton):
    def __init__(self, data: PCAData):
        super().__init__(data)
        self._attr_name = "Start Workflow"
        self._attr_unique_id = f"{DOMAIN}_start_workflow"
        self.entity_id = "button.start_workflow"
        self._attr_icon = "mdi:play"

    async def async_press(self) -> None:
        await self.hass.services.async_call(DOMAIN, "start_guided_analysis", {}, blocking=False)

class StopWorkflowButton(_BaseDeviceButton):
    def __init__(self, data: PCAData):
        super().__init__(data)
        self._attr_name = "Stop Workflow"
        self._attr_unique_id = f"{DOMAIN}_stop_workflow"
        self.entity_id = "button.stop_workflow"
        self._attr_icon = "mdi:stop"

    async def async_press(self) -> None:
        await self.hass.services.async_call(DOMAIN, "workflow_stop", {}, blocking=False)

class ResetValuesButton(_BaseDeviceButton):
    def __init__(self, data: PCAData):
        super().__init__(data)
        self._attr_name = "Reset Values"
        self._attr_unique_id = f"{DOMAIN}_reset_values"
        self.entity_id = "button.reset_values"
        self._attr_icon = "mdi:backup-restore"

    async def async_press(self) -> None:
        self.data.measure_results.clear()
        self.data.measure_history.clear()
        await self.data.async_save()
        async_dispatcher_send(self.hass, SIGNAL_MEASURE)

class StartMeasureButton(ButtonEntity):
    _attr_has_entity_name = False

    def __init__(self, data: PCAData, circuit_id: str):
        self.data = data
        self._circuit_id = circuit_id
        self._attr_name = f"Start Measure {circuit_id}"
        self._attr_unique_id = f"{DOMAIN}_start_measure_{circuit_id.lower()}"
        self.entity_id = f"button.start_measure_{circuit_id.lower()}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name="Power Consumption Analyser",
            manufacturer="Custom",
        )

    async def async_press(self) -> None:
        self.data.measure_switches[self._circuit_id].begin()
