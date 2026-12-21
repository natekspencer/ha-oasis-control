"""Tests for the repair that resets a device's cloud connection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from bleak.exc import BleakError
import pytest

from custom_components.oasis_mini.const import DOMAIN
from custom_components.oasis_mini.coordinator import (
    OasisDeviceCoordinator,
    mqtt_blocked_issue_id,
)
from custom_components.oasis_mini.pyoasiscontrol import OasisBleClient, OasisDevice
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
import homeassistant.util.dt as dt_util

from .common import MockConfigEntry
from .conftest import SERIAL_NUMBER

ISSUE_ID = mqtt_blocked_issue_id(SERIAL_NUMBER)


@pytest.fixture
def coordinator(init_integration: MockConfigEntry) -> OasisDeviceCoordinator:
    """Return the loaded entry's coordinator."""
    return init_integration.runtime_data


@pytest.fixture
def ble(coordinator: OasisDeviceCoordinator) -> MagicMock:
    """Add a Bluetooth client for the test device that resets successfully."""
    client = MagicMock(spec=OasisBleClient)
    client.address = "AA:AA:AA:AA:AA:AA"
    client.serial_number = SERIAL_NUMBER
    client.is_connected = True
    client.suspended = False
    client.mqtt_blocked = None
    client.mqtt_blocked_updated = None
    client.mqtt_connected = None
    client.async_reset_cloud_certificates = AsyncMock(return_value=True)
    coordinator.ble_clients[client.address] = client
    return client


async def _report_wifi_status(
    hass: HomeAssistant, device: OasisDevice, ble: MagicMock, blocked: bool | None
) -> None:
    """Have the device report its Wi-Fi status over Bluetooth."""
    ble.mqtt_blocked = blocked
    ble.mqtt_blocked_updated = dt_util.utcnow()
    device.update_from_status_dict(
        {"remote_access_updated": dt_util.utcnow()}, source=ble
    )
    await hass.async_block_till_done()


def _issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)


async def test_issue_raised_and_cleared(
    hass: HomeAssistant, device: OasisDevice, ble: MagicMock
) -> None:
    """A blocked broker connection raises a repair until the device reconnects."""
    await _report_wifi_status(hass, device, ble, None)
    assert _issue(hass) is None

    await _report_wifi_status(hass, device, ble, True)
    issue = _issue(hass)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {"name": device.name}

    # Not knowing yet (e.g. the broker connection only just dropped) keeps it
    await _report_wifi_status(hass, device, ble, None)
    assert _issue(hass) is not None

    await _report_wifi_status(hass, device, ble, False)
    assert _issue(hass) is None


async def test_issue_removed_on_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """The repair doesn't outlive the integration."""
    await _report_wifi_status(hass, device, ble, True)
    assert _issue(hass) is not None

    await hass.config_entries.async_unload(init_integration.entry_id)
    assert _issue(hass) is None


async def test_reset_resuspends_bluetooth_for_http(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """Bluetooth is woken up for the reset, then left to local HTTP again."""
    ble.suspended = True
    http = MagicMock(is_connected=True)
    coordinator.http_clients[SERIAL_NUMBER] = http

    async def _reset() -> bool:
        assert not ble.suspended
        return True

    ble.async_reset_cloud_certificates.side_effect = _reset
    assert await coordinator.async_reset_cloud_connection(device)
    await hass.async_block_till_done()

    assert ble.suspended
    ble.async_disconnect.assert_awaited_once()


def _slow(reset: Callable[[], Any]) -> tuple[AsyncMock, asyncio.Event]:
    """Return a reset that only finishes once released, and its release."""
    release = asyncio.Event()

    async def _reset() -> Any:
        await release.wait()
        return reset()

    return AsyncMock(side_effect=_reset), release


async def _run_progress(
    hass: HomeAssistant, manager: Any, result: Any, release: asyncio.Event
) -> Any:
    """Check the reset shows progress, then let it finish and continue the flow."""
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "reset"
    assert result["description_placeholders"]["name"] == "Oasis"
    release.set()
    await hass.async_block_till_done()
    return await manager.async_configure(result["flow_id"])


async def _start_repair(
    hass: HomeAssistant, ble: MagicMock, reset: Callable[[], Any]
) -> Any:
    """Start the repair's fix flow, confirm it and let the reset finish."""
    ble.async_reset_cloud_certificates, release = _slow(reset)
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, context={"issue_id": ISSUE_ID})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await manager.async_configure(result["flow_id"], {})
    return await _run_progress(hass, manager, result, release)


def _raise(err: Exception) -> Callable[[], Any]:
    def _reset() -> Any:
        raise err

    return _reset


async def test_repair_fixes_connection(
    hass: HomeAssistant, device: OasisDevice, ble: MagicMock
) -> None:
    """Confirming the repair resets the certificates and resolves the issue."""
    await _report_wifi_status(hass, device, ble, True)

    result = await _start_repair(hass, ble, lambda: True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    ble.async_reset_cloud_certificates.assert_awaited_once()
    assert _issue(hass) is None


@pytest.mark.parametrize(
    ("reset", "reason"),
    [
        (lambda: False, "reset_failed"),
        (_raise(BleakError("out of range")), "reset_unreachable"),
    ],
    ids=["failed", "unreachable"],
)
async def test_repair_not_fixed(
    hass: HomeAssistant,
    device: OasisDevice,
    ble: MagicMock,
    reset: Callable[[], Any],
    reason: str,
) -> None:
    """A reset that doesn't reconnect the device keeps the issue and says why."""
    await _report_wifi_status(hass, device, ble, True)

    result = await _start_repair(hass, ble, reset)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert _issue(hass) is not None


async def test_repair_after_device_removed(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """The repair stops if the integration no longer has the device."""
    await _report_wifi_status(hass, device, ble, True)
    coordinator.data = []

    assert await async_setup_component(hass, "repairs", {})
    result = await repairs_flow_manager(hass).async_init(
        DOMAIN, context={"issue_id": ISSUE_ID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


async def test_reset_keeps_bluetooth_while_running(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """Local HTTP doesn't suspend Bluetooth until the reset is verified."""
    ble.suspended = True
    coordinator.http_clients[SERIAL_NUMBER] = MagicMock(is_connected=True)

    async def _reset() -> bool:
        # e.g. a successful HTTP poll while the reset waits for the device
        coordinator._async_select_client(device)
        assert not ble.suspended
        return True

    ble.async_reset_cloud_certificates.side_effect = _reset
    assert await coordinator.async_reset_cloud_connection(device)
    await hass.async_block_till_done()

    assert ble.suspended


async def test_issue_cleared_by_live_mqtt(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """Publishing live over MQTT after Bluetooth reported a blockage clears it."""
    await _report_wifi_status(hass, device, ble, True)
    assert _issue(hass) is not None

    # Older than the Bluetooth reading, so it doesn't show a reconnection
    mock_mqtt_client.last_live_seen.return_value = ble.mqtt_blocked_updated - (
        timedelta(seconds=1)
    )
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is not None

    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None


async def test_reset_skipped_once_reconnected(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """A device that reconnected since the issue was raised isn't reset."""
    await _report_wifi_status(hass, device, ble, True)
    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()

    assert await coordinator.async_reset_cloud_connection(device)

    ble.async_reset_cloud_certificates.assert_not_awaited()
    assert _issue(hass) is None


async def test_issue_removed_with_device(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_cloud_client: MagicMock,
) -> None:
    """The repair goes when its device is removed from the account."""
    await _report_wifi_status(hass, device, ble, True)
    assert _issue(hass) is not None

    mock_cloud_client.async_get_devices.return_value = []
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert _issue(hass) is None


async def test_issue_not_raised_while_shutting_down(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """A report arriving during unload doesn't raise an issue again."""
    coordinator._shutting_down = True

    await _report_wifi_status(hass, device, ble, True)

    assert _issue(hass) is None


async def _report_reading(
    hass: HomeAssistant, device: OasisDevice, ble: MagicMock, blocked: bool | None
) -> None:
    """Have Bluetooth read the broker state, a moment after any earlier reading."""
    await asyncio.sleep(0.001)
    await _report_wifi_status(hass, device, ble, blocked)


async def test_live_mqtt_clears_after_unknown_reading(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """A reading that can't tell neither clears the issue nor stops live recovery."""
    await _report_reading(hass, device, ble, True)
    await _report_reading(hass, device, ble, None)
    assert _issue(hass) is not None

    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None


async def test_issue_not_raised_again_by_old_reading(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """Only a newer blocked reading raises the issue again after live recovery."""
    await _report_reading(hass, device, ble, True)
    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None

    # Home Assistant's own broker connection drops
    mock_mqtt_client.last_live_seen.return_value = None
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None

    await _report_reading(hass, device, ble, True)
    assert _issue(hass) is not None


async def test_reset_runs_without_live_recovery(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """A reading that the broker isn't blocked, without live MQTT, doesn't skip it.

    e.g. the cloud's HTTP API going down, which doesn't show MQTT reconnected.
    """
    await _report_reading(hass, device, ble, True)
    await _report_reading(hass, device, ble, False)

    assert await coordinator.async_reset_cloud_connection(device)
    ble.async_reset_cloud_certificates.assert_awaited_once()


async def test_reset_keeps_hold_of_overlapping_sync(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """A reset ending during the first Bluetooth sync doesn't let HTTP suspend it."""
    coordinator.http_clients[SERIAL_NUMBER] = MagicMock(is_connected=True)
    # The first sync holds Bluetooth connected
    coordinator._ble_syncing[ble.address] += 1

    assert await coordinator.async_reset_cloud_connection(device)
    await hass.async_block_till_done()

    assert not ble.suspended
    coordinator._async_release_ble_hold(ble.address)
    coordinator._async_select_client(device)
    assert ble.suspended


async def test_live_mqtt_clears_without_bluetooth(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """Live MQTT clears the issue even once Bluetooth is turned off."""
    await _report_reading(hass, device, ble, True)
    del coordinator.ble_clients[ble.address]

    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None


async def test_open_repair_skips_reset_after_recovery(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """A repair form left open doesn't reset a device that has since reconnected."""
    await _report_reading(hass, device, ble, True)
    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
    coordinator._async_on_mqtt_connection_change()
    assert _issue(hass) is None

    assert await coordinator.async_reset_cloud_connection(device)
    ble.async_reset_cloud_certificates.assert_not_awaited()


async def test_reset_leaves_newer_issue(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """A reset only clears the issue it was for, not one raised meanwhile."""
    await _report_reading(hass, device, ble, True)

    async def _reset() -> bool:
        # Reconnects, then is blocked again before the reset finishes
        await _report_reading(hass, device, ble, False)
        await _report_reading(hass, device, ble, True)
        return True

    ble.async_reset_cloud_certificates.side_effect = _reset
    assert await coordinator.async_reset_cloud_connection(device)
    assert _issue(hass) is not None


@pytest.mark.parametrize(
    "outcome", [False, BleakError("disconnected")], ids=["no_reply", "error"]
)
async def test_reset_succeeds_on_live_mqtt(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
    outcome: bool | Exception,
) -> None:
    """Publishing live during the reset counts, even if Bluetooth can't confirm."""
    await _report_reading(hass, device, ble, True)

    async def _reset() -> bool:
        await asyncio.sleep(0.001)
        mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    ble.async_reset_cloud_certificates.side_effect = _reset
    assert await coordinator.async_reset_cloud_connection(device)
    assert _issue(hass) is None


async def test_open_repair_without_bluetooth_after_recovery(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
    mock_mqtt_client: MagicMock,
) -> None:
    """A repair form left open succeeds once the device reconnected, Bluetooth or not."""
    await _report_reading(hass, device, ble, True)
    del coordinator.ble_clients[ble.address]
    mock_mqtt_client.last_live_seen.return_value = dt_util.utcnow()

    assert await coordinator.async_reset_cloud_connection(device)
    ble.async_reset_cloud_certificates.assert_not_awaited()


async def test_reset_skipped_once_bluetooth_reads_connected(
    hass: HomeAssistant,
    coordinator: OasisDeviceCoordinator,
    device: OasisDevice,
    ble: MagicMock,
) -> None:
    """Bluetooth reading the broker connected shows there's nothing to reset."""
    await _report_reading(hass, device, ble, True)
    ble.mqtt_connected = True
    await _report_reading(hass, device, ble, False)
    assert _issue(hass) is None

    assert await coordinator.async_reset_cloud_connection(device)
    ble.async_reset_cloud_certificates.assert_not_awaited()
