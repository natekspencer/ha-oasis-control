"""Tests for the local HTTP transport and transport selection."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
import pytest
from yarl import URL

from custom_components.oasis_mini.const import DOMAIN
from custom_components.oasis_mini.coordinator import OasisDeviceCoordinator
from custom_components.oasis_mini.pyoasiscontrol import OasisBleClient, OasisHttpClient
from homeassistant.config_entries import SOURCE_DHCP, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.storage import Store

from .common import AiohttpClientMocker, AiohttpClientMockResponse, MockConfigEntry
from .conftest import SERIAL_NUMBER

HOST = "10.0.0.5"
BASE_URL = f"http://{HOST}/"
MAC = "3C:84:27:CC:F0:DC"
# Playing track 101 of [101, 102] at line 50, firmware 3.54
STATUS = "4;0;300;101,102;0;50;21;0;0;100;#d2b48c;0;0;200;1;1;6;1;3.54"
TEXT = {"content-type": "text/plain"}


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up the sensor platform for the connection sensor."""
    return [Platform.SENSOR]


@pytest.fixture
def device_status() -> dict[str, Any]:
    """Report nothing over MQTT, like firmware 3.54 with remote access inactive."""
    return {}


@pytest.fixture(autouse=True)
def mock_cloud_ip(mock_cloud_client: MagicMock) -> None:
    """Report the device's LAN IP from the cloud."""
    mock_cloud_client.async_get_devices.return_value[0]["ip"] = HOST


@pytest.fixture(autouse=True)
def no_command_delay() -> Generator[None]:
    """Poll right after a command instead of waiting for the device."""
    with patch(
        "custom_components.oasis_mini.coordinator.HTTP_COMMAND_REFRESH_DELAY", 0
    ):
        yield


def mock_device(aioclient_mock: AiohttpClientMocker, status: str = STATUS) -> None:
    """Answer the device's HTTP API, which takes the command as the query key."""
    replies = {
        "GETSTATUS": status,
        "GETMAC": f"{MAC}\n",
        "GETSCH": '{"actions":[]}',
        "CMDPLAY": "OK",
    }

    async def _reply(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method, url, text=replies[next(iter(url.query))], headers=TEXT
        )

    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, side_effect=_reply)


def mock_device_offline(aioclient_mock: AiohttpClientMocker) -> None:
    """Make the device's HTTP API unreachable (e.g. HTTP mode is off)."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, exc=ClientError("unreachable"))


async def poll(hass: HomeAssistant, coordinator: OasisDeviceCoordinator) -> None:
    """Run the device's HTTP poll loop once more."""
    coordinator._http_refresh[SERIAL_NUMBER].set()
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done()


def connection_state(hass: HomeAssistant) -> str:
    """Return the state of the device's connection sensor."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "oasis_mini", f"{SERIAL_NUMBER}-connection"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    return state.state


BLE_ADDRESS = "AA:BB:CC:DD:EE:FF"


def ble_stub(**attrs: Any) -> MagicMock:
    """Return a mock Bluetooth client for the test device."""
    client = MagicMock(spec=OasisBleClient)
    client.address = BLE_ADDRESS
    client.serial_number = SERIAL_NUMBER
    client.is_connected = True
    client.suspended = False
    client.async_get_all = AsyncMock()
    client.async_disconnect = AsyncMock()
    for name, value in attrs.items():
        setattr(client, name, value)
    return client


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> OasisDeviceCoordinator:
    """Return the coordinator once the first HTTP poll has run."""
    coordinator = entry.runtime_data
    await poll(hass, coordinator)
    return coordinator


async def test_http_preferred_when_available(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    platforms: list[Platform],
) -> None:
    """A device answering on the LAN is controlled over HTTP and fully read."""
    mock_device(aioclient_mock)
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.oasis_mini.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    coordinator = await setup(hass, mock_config_entry)

    device = coordinator.data[0]
    assert isinstance(device.client, OasisHttpClient)
    assert device.client.host == HOST
    assert device.mac_address == MAC
    assert device.software_version == "3.54"
    assert device.progress == 50
    assert connection_state(hass) == "local"


async def test_http_unavailable_uses_mqtt(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """Without HTTP mode the device stays on the cloud MQTT transport."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)

    device = coordinator.data[0]
    assert device.client is mock_mqtt_client
    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected


async def test_http_lost_falls_back_to_mqtt_and_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """Losing HTTP falls back to MQTT, and HTTP is used again once it answers."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    assert isinstance(device.client, OasisHttpClient)

    mock_device_offline(aioclient_mock)
    await poll(hass, coordinator)
    assert device.client is mock_mqtt_client

    mock_device(aioclient_mock)
    await poll(hass, coordinator)
    assert isinstance(device.client, OasisHttpClient)


async def test_http_lost_falls_back_to_bluetooth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """Bluetooth is preferred over MQTT when HTTP is lost."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]

    # Not yet suspended, e.g. it was found moments before HTTP was lost
    ble_client = ble_stub()
    coordinator.ble_clients[BLE_ADDRESS] = ble_client

    mock_device_offline(aioclient_mock)
    await poll(hass, coordinator)

    assert device.client is ble_client
    ble_client.async_get_all.assert_awaited_once_with(device)


async def test_http_suspends_bluetooth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """Bluetooth is disconnected while HTTP is in use, freeing it for the app."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    ble = ble_stub()
    coordinator.ble_clients[BLE_ADDRESS] = ble
    device.attach_client(ble)

    mock_device(aioclient_mock)
    await poll(hass, coordinator)
    await poll(hass, coordinator)

    assert isinstance(device.client, OasisHttpClient)
    assert ble.suspended
    ble.async_disconnect.assert_awaited_once()
    # Kept, so it can reconnect when HTTP is lost
    assert coordinator.ble_clients[BLE_ADDRESS] is ble


async def test_http_lost_resumes_bluetooth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """Losing HTTP reconnects suspended Bluetooth right away and switches to it."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    ble = ble_stub(is_connected=False, suspended=True)

    async def _connect() -> None:
        assert not ble.suspended
        ble.is_connected = True

    ble.async_connect = AsyncMock(side_effect=_connect)
    ble.legacy_firmware = False
    coordinator.ble_clients[BLE_ADDRESS] = ble

    mock_device_offline(aioclient_mock)
    with patch(
        "homeassistant.components.bluetooth.async_address_present", return_value=True
    ):
        await poll(hass, coordinator)

    assert not ble.suspended
    ble.async_connect.assert_awaited_once()
    assert device.client is ble
    ble.async_get_all.assert_awaited_with(device)
    ble.async_disconnect.assert_not_awaited()


async def test_resume_out_of_range_leaves_no_reconnect_task(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A resume that finds the table out of range doesn't block later reconnects."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    ble = ble_stub(is_connected=False, suspended=True)
    ble.async_close = AsyncMock()
    coordinator.ble_clients[BLE_ADDRESS] = ble

    mock_device_offline(aioclient_mock)
    with patch(
        "homeassistant.components.bluetooth.async_address_present", return_value=False
    ):
        await poll(hass, coordinator)

    assert BLE_ADDRESS not in coordinator.ble_clients
    assert BLE_ADDRESS not in coordinator._ble_reconnect_tasks


async def test_cancelled_reconnect_keeps_its_replacement(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A cancelled reconnect still cleaning up doesn't drop its replacement's entry."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    connecting = asyncio.Event()
    cleanup = asyncio.Event()
    ble = ble_stub(is_connected=False)

    async def _connect() -> None:
        try:
            connecting.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Like tearing down a half-made connection
            await cleanup.wait()
            raise

    ble.async_connect = AsyncMock(side_effect=_connect)
    coordinator.ble_clients[BLE_ADDRESS] = ble

    with patch(
        "homeassistant.components.bluetooth.async_address_present", return_value=True
    ):
        coordinator._async_resume_ble(ble, device)
        await connecting.wait()
        first = coordinator._ble_reconnect_tasks[BLE_ADDRESS]
        coordinator._async_suspend_ble(ble)
        await asyncio.sleep(0)
        connecting.clear()
        coordinator._async_resume_ble(ble, device)
        replacement = coordinator._ble_reconnect_tasks[BLE_ADDRESS]
        cleanup.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert first.done()
        assert coordinator._ble_reconnect_tasks.get(BLE_ADDRESS) is replacement
        replacement.cancel()
        await hass.async_block_till_done()


async def test_bluetooth_found_during_http_synced_then_suspended(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A table found over Bluetooth while on HTTP is synced once, then suspended."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    ble = ble_stub(legacy_firmware=False)
    ble.async_get_serial_number = AsyncMock(return_value=SERIAL_NUMBER)

    suspended_during_sync: list[bool] = []

    async def _sync(_device: object) -> None:
        # An HTTP poll during the sync doesn't cut it short
        await poll(hass, coordinator)
        suspended_during_sync.append(ble.suspended)

    ble.async_get_all.side_effect = _sync

    with (
        patch(
            "custom_components.oasis_mini.coordinator.OasisBleClient",
            return_value=ble,
        ),
        patch.object(coordinator, "_async_ble_retry", AsyncMock(return_value=True)),
        patch("homeassistant.components.bluetooth.async_ble_device_from_address"),
    ):
        await coordinator._async_probe_ble(BLE_ADDRESS)
    await hass.async_block_till_done()

    ble.async_get_all.assert_awaited_once_with(device)
    assert suspended_during_sync == [False]
    assert isinstance(device.client, OasisHttpClient)
    assert ble.suspended
    ble.async_disconnect.assert_awaited_once()


async def test_http_command_refreshes_status(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A command over HTTP is followed by a status poll, as HTTP doesn't push."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]

    mock_device(aioclient_mock, STATUS.replace("4;0;300", "5;0;300", 1))
    await device.async_play()
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done()

    assert [str(call[1].query_string) for call in aioclient_mock.mock_calls] == [
        "CMDPLAY=",
        "GETSTATUS=",
    ]
    assert device.status_code == 5


NEW_HOST = "10.0.0.9"


async def test_device_reported_ip_updates_host(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_cloud_client: MagicMock,
) -> None:
    """The device's own IP wins over a stale cloud one until the cloud changes."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    client = coordinator.http_clients[SERIAL_NUMBER]

    device.update_from_status_dict({"wifi_ip": NEW_HOST})
    assert client.host == NEW_HOST

    # The cloud still reports the old address, which mustn't override it
    await coordinator.async_refresh()
    assert client.host == NEW_HOST

    # A changed cloud address is the newest information, so it's used
    mock_cloud_client.async_get_devices.return_value[0]["ip"] = "10.0.0.7"
    await coordinator.async_refresh()
    assert client.host == "10.0.0.7"


async def test_dhcp_updates_host_before_device_reached(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """DHCP finds a registered device's address, even before it has been reached."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    assert not coordinator.data[0].is_initialized
    dr.async_get(hass).async_get_or_create(
        config_entry_id=init_integration.entry_id,
        identifiers={(DOMAIN, SERIAL_NUMBER)},
        connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac(MAC))},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=NEW_HOST, hostname="esp32", macaddress=MAC.replace(":", "").lower()
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert coordinator.http_clients[SERIAL_NUMBER].host == NEW_HOST


async def test_dhcp_for_unknown_mac_is_ignored(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A DHCP discovery for an unregistered MAC changes nothing."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip=NEW_HOST, hostname="other", macaddress="001122334455"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert coordinator.http_clients[SERIAL_NUMBER].host == HOST


async def test_same_address_rechecks_http_right_away(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """Hearing from the device again while HTTP is down retries without waiting."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    assert not coordinator._http_refresh[SERIAL_NUMBER].is_set()

    mock_device(aioclient_mock)
    coordinator.async_update_host(device, HOST, "DHCP")
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done()

    assert isinstance(device.client, OasisHttpClient)


async def test_html_reply_is_not_the_device(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """Something else answering on the device's IP (e.g. a router) isn't used."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        BASE_URL,
        text="<html>Router login</html>",
        headers={"content-type": "text/html"},
    )
    coordinator = await setup(hass, init_integration)

    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected
    assert coordinator.data[0].client is mock_mqtt_client


async def test_slow_fallback_sync_does_not_block_http_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """HTTP is retried, and used again, while the fallback is still syncing."""
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    stuck = asyncio.Event()

    async def _stuck_sync(_device: object) -> None:
        await stuck.wait()

    mock_mqtt_client.async_get_all = AsyncMock(side_effect=_stuck_sync)

    mock_device_offline(aioclient_mock)
    await poll(hass, coordinator)
    assert device.client is mock_mqtt_client
    mock_mqtt_client.async_get_all.assert_called_once()

    mock_device(aioclient_mock)
    await poll(hass, coordinator)
    assert isinstance(device.client, OasisHttpClient)
    stuck.set()


async def test_http_takeover_applies_owned_fields(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """When HTTP takes over from BLE, its snapshot is applied in full right away."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    ble = ble_stub(status_fields=frozenset({"playlist", "playlist_index", "progress"}))
    coordinator.ble_clients[BLE_ADDRESS] = ble
    device.attach_client(ble)
    device.update_from_status_dict({"playlist": [301]}, source=ble)

    mock_device(aioclient_mock)
    await poll(hass, coordinator)

    assert isinstance(device.client, OasisHttpClient)
    assert device.playlist == [101, 102]


async def test_mac_kept_when_schedule_fails(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A MAC address fetched over HTTP is kept even if the schedule request fails."""
    replies = {"GETSTATUS": STATUS, "GETMAC": f"{MAC}\n"}

    async def _reply(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        if (query := next(iter(url.query))) not in replies:
            raise ClientError("schedule unavailable")
        return AiohttpClientMockResponse(method, url, text=replies[query], headers=TEXT)

    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, side_effect=_reply)
    coordinator = await setup(hass, init_integration)

    assert coordinator.data[0].mac_address == MAC
    # The schedule is optional, so local control is still used
    assert isinstance(coordinator.data[0].client, OasisHttpClient)


def mock_device_replies(
    aioclient_mock: AiohttpClientMocker, replies: dict[str, str]
) -> None:
    """Answer the device's HTTP API from the given replies."""

    async def _reply(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method, url, text=replies[next(iter(url.query))], headers=TEXT
        )

    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, side_effect=_reply)


async def test_full_sync_retried_until_identified(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A device answering without its MAC keeps getting the full sync."""
    replies = {"GETSTATUS": STATUS, "GETMAC": "", "GETSCH": "{}"}
    mock_device_replies(aioclient_mock, replies)
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]
    assert not device.is_initialized

    replies["GETMAC"] = MAC
    await poll(hass, coordinator)

    assert device.mac_address == MAC
    assert device.is_initialized


async def test_different_device_at_address_not_used(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """Another table answering on the device's old IP isn't controlled."""
    device = init_integration.runtime_data.data[0]
    device.update_from_status_dict({"mac_address": "11:22:33:44:55:66"})
    mock_device(aioclient_mock)
    coordinator = await setup(hass, init_integration)

    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected
    assert device.client is mock_mqtt_client
    assert device.mac_address == "11:22:33:44:55:66"


async def test_reply_from_previous_host_ignored(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A reply that arrives after the device moved isn't applied."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    client = coordinator.http_clients[SERIAL_NUMBER]
    device = coordinator.data[0]

    async def _reply(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        client.host = "10.0.0.99"  # Moved while the request was in flight
        return AiohttpClientMockResponse(method, url, text=STATUS, headers=TEXT)

    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, side_effect=_reply)
    client._connected = True  # Previously connected at the old address

    with pytest.raises(ValueError, match="moved"):
        await client.async_get_status(device)
    assert not client.is_connected
    assert client.last_status is None


async def test_version_fetched_when_status_lacks_it(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """Firmware whose status has no version still gets identified over HTTP."""
    status = STATUS.rsplit(";", 1)[0]  # 18 fields, no trailing version
    mock_device_replies(
        aioclient_mock,
        {"GETSTATUS": status, "GETMAC": MAC, "GETSOFTWAREVER": "2.80", "GETSCH": "{}"},
    )
    coordinator = await setup(hass, init_integration)
    device = coordinator.data[0]

    assert device.software_version == "2.80"
    assert device.is_initialized


async def test_mac_and_status_must_come_from_same_host(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A MAC from one address can't vouch for status from another."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    client = coordinator.http_clients[SERIAL_NUMBER]
    device = coordinator.data[0]

    async def _reply(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        if next(iter(url.query)) == "GETMAC":
            client.host = "10.0.0.99"  # Moved right after identifying itself
            return AiohttpClientMockResponse(method, url, text=MAC, headers=TEXT)
        return AiohttpClientMockResponse(method, url, text=STATUS, headers=TEXT)

    aioclient_mock.clear_requests()
    aioclient_mock.get(BASE_URL, side_effect=_reply)

    with pytest.raises(ValueError, match="moved"):
        await client.async_get_all(device)
    assert not client.is_connected
    assert client.last_status is None
    assert device.mac_address is None


async def test_known_device_must_confirm_identity(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """A device with a known MAC isn't used if the address doesn't report one."""
    device = init_integration.runtime_data.data[0]
    device.update_from_status_dict({"mac_address": MAC})
    mock_device_replies(
        aioclient_mock, {"GETSTATUS": STATUS, "GETMAC": "", "GETSCH": "{}"}
    )
    coordinator = await setup(hass, init_integration)

    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected
    assert device.client is mock_mqtt_client


async def test_registered_mac_checked_after_restart(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    platforms: list[Platform],
) -> None:
    """The MAC from the device registry guards HTTP before the device is reached."""
    mock_config_entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, SERIAL_NUMBER)},
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    mock_device(aioclient_mock)  # Answers with a different MAC
    with patch("custom_components.oasis_mini.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    coordinator = await setup(hass, mock_config_entry)

    device = coordinator.data[0]
    assert device.mac_address == "11:22:33:44:55:66"
    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected
    assert device.client is mock_mqtt_client


async def test_identity_rechecked_periodically(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """A different device answering at the same address is noticed by a later check."""
    mock_device(aioclient_mock)
    with patch("custom_components.oasis_mini.coordinator.HTTP_IDENTITY_CHECK_POLLS", 2):
        coordinator = await setup(hass, init_integration)
        device = coordinator.data[0]
        assert isinstance(device.client, OasisHttpClient)

        # Another table takes over the address
        mock_device_replies(
            aioclient_mock,
            {"GETSTATUS": STATUS, "GETMAC": "11:22:33:44:55:66", "GETSCH": "{}"},
        )
        for _ in range(3):
            await poll(hass, coordinator)

    assert not coordinator.http_clients[SERIAL_NUMBER].is_connected
    assert not isinstance(device.client, OasisHttpClient)


async def test_dhcp_address_kept_until_entry_loads(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    platforms: list[Platform],
) -> None:
    """A DHCP sighting while the entry isn't loaded is applied when it's set up."""
    mock_device_offline(aioclient_mock)
    mock_config_entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, SERIAL_NUMBER)},
        connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac(MAC))},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=NEW_HOST, hostname="esp32", macaddress=MAC.replace(":", "").lower()
        ),
    )
    assert result["type"] is FlowResultType.ABORT

    with patch("custom_components.oasis_mini.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.http_clients[SERIAL_NUMBER].host == NEW_HOST
    assert coordinator._pending_hosts == {}


async def test_dhcp_address_during_setup_is_handed_over(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    platforms: list[Platform],
) -> None:
    """A sighting after the cache is loaded, but before setup finishes, is used."""
    mock_device_offline(aioclient_mock)
    mock_config_entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, SERIAL_NUMBER)},
        connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac(MAC))},
    )
    devices = mock_cloud_client.async_get_devices.return_value

    async def _get_devices_while_dhcp_reports() -> list[dict[str, Any]]:
        # The entry is setting up: its coordinator has read its store already
        assert mock_config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=NEW_HOST, hostname="esp32", macaddress=MAC.replace(":", "").lower()
            ),
        )
        assert result["type"] is FlowResultType.ABORT
        return devices

    mock_cloud_client.async_get_devices.side_effect = _get_devices_while_dhcp_reports

    with patch("custom_components.oasis_mini.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.http_clients[SERIAL_NUMBER].host == NEW_HOST
    assert coordinator._pending_hosts == {}


async def test_dhcp_save_overlapping_setup_is_not_lost(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    platforms: list[Platform],
) -> None:
    """Setup starting while a DHCP sighting is being saved still picks it up."""
    mock_device_offline(aioclient_mock)
    mock_config_entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, SERIAL_NUMBER)},
        connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac(MAC))},
    )
    release = asyncio.Event()
    load = Store.async_load
    paused = False

    async def _paused_load(self: Store) -> Any:
        nonlocal paused
        if not paused:  # The DHCP flow's read waits for disk
            paused = True
            await release.wait()
        return await load(self)

    with (
        patch.object(Store, "async_load", _paused_load),
        patch("custom_components.oasis_mini.PLATFORMS", platforms),
    ):
        flow = hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_DHCP},
                data=DhcpServiceInfo(
                    ip=NEW_HOST,
                    hostname="esp32",
                    macaddress=MAC.replace(":", "").lower(),
                ),
            )
        )
        async with asyncio.timeout(5):
            while not paused:
                await asyncio.sleep(0.01)

        # Setup starts while the flow is still waiting on the store
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        for _ in range(20):
            await asyncio.sleep(0.01)
        # The coordinator exists, but its cache load waits for the flow's save
        assert not setup_task.done()

        release.set()
        assert (await flow)["type"] is FlowResultType.ABORT
        assert await setup_task
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.http_clients[SERIAL_NUMBER].host == NEW_HOST


async def test_applied_dhcp_address_survives_restart(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
) -> None:
    """An address found by DHCP is still used after a restart, over the cloud's."""
    mock_device_offline(aioclient_mock)
    coordinator = await setup(hass, init_integration)
    coordinator.async_update_host(coordinator.data[0], NEW_HOST, "DHCP")

    # Restart: the cloud still reports the old address
    assert await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    coordinator = init_integration.runtime_data
    assert coordinator.http_clients[SERIAL_NUMBER].host == NEW_HOST


@pytest.mark.parametrize(("zone", "command"), [(1, "WRILED"), (2, "WRILED2")])
async def test_led_command(zone: int, command: str) -> None:
    """Each LED strip is set with its own command."""
    client = OasisHttpClient("10.0.0.5")
    client._async_get = AsyncMock(return_value="OK")

    await client.async_send_led_command(MagicMock(), "3", "#ff0000", 10, 80, zone=zone)

    client._async_get.assert_awaited_once_with(params={command: "3;0;#ff0000;10;80"})
