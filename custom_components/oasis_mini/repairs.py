"""Repairs for the Oasis devices integration."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .coordinator import OasisDeviceCoordinator, async_get_coordinator
from .pyoasiscontrol import OasisDevice


class MqttBlockedRepairFlow(RepairsFlow):
    """
    Fix a device that reaches the cloud but not its MQTT broker.

    Its cloud certificates are reset over Bluetooth. That runs as a progress step,
    since the device can take a minute or two to reconnect to the cloud.
    """

    _coordinator: OasisDeviceCoordinator
    _device: OasisDevice
    _reset_task: asyncio.Task[bool] | None = None
    _reset_error: str = ""

    def __init__(self, entry_id: str, serial: str) -> None:
        """Store which entry and device the issue is for."""
        self._entry_id = entry_id
        self._serial = serial

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Find the device, then ask to confirm the reset."""
        coordinator = async_get_coordinator(self.hass, self._entry_id)
        device = next(
            (
                d
                for d in (coordinator.data if coordinator else None) or []
                if d.serial_number == self._serial
            ),
            None,
        )
        if coordinator is None or device is None:
            return self.async_abort(reason="not_loaded")
        self._coordinator = coordinator
        self._device = device
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain the reset and start it once confirmed."""
        if user_input is not None:
            return await self.async_step_reset()
        return self.async_show_form(
            step_id="confirm", description_placeholders=self._placeholders
        )

    async def async_step_reset(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Reset the device's cloud certificates, showing progress meanwhile."""
        if self._reset_task is None:
            self._reset_task = self.hass.async_create_task(
                self._coordinator.async_reset_cloud_connection(self._device)
            )
        if not self._reset_task.done():
            return self.async_show_progress(
                step_id="reset",
                progress_action="reset",
                progress_task=self._reset_task,
                description_placeholders=self._placeholders,
            )
        try:
            next_step = "reset_done" if self._reset_task.result() else "reset_failed"
        except HomeAssistantError as err:
            self._reset_error = str(err)
            next_step = "reset_unreachable"
        finally:
            self._reset_task = None
        return self.async_show_progress_done(next_step_id=next_step)

    async def async_step_reset_done(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Resolve the issue, since the device reconnected to the cloud."""
        return self.async_create_entry(data={})

    async def async_step_reset_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain that the device didn't reconnect to the cloud in time."""
        return self.async_abort(
            reason="reset_failed", description_placeholders=self._placeholders
        )

    async def async_step_reset_unreachable(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain that the device couldn't be reached over Bluetooth."""
        return self.async_abort(
            reason="reset_unreachable", description_placeholders=self._placeholders
        )

    @property
    def _placeholders(self) -> dict[str, str]:
        """Return the placeholders the flow's messages use."""
        return {
            "name": self._device.name or self._device.serial_number or "",
            "error": self._reset_error,
        }


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create a flow to fix an issue raised by this integration."""
    assert data is not None
    return MqttBlockedRepairFlow(str(data["entry_id"]), str(data["serial"]))
