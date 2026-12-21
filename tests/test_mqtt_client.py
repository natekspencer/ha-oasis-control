"""Tests for the Oasis MQTT client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import aiomqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode
import pytest

from custom_components.oasis_mini.pyoasiscontrol import OasisDevice, OasisMqttClient
from custom_components.oasis_mini.pyoasiscontrol.clients.mqtt_client import (
    STATUS_TOPICS,
)

SERIAL = "OM1"


@pytest.fixture
def device() -> OasisDevice:
    """Return a device."""
    return OasisDevice(model="Oasis Mini", serial_number=SERIAL)


@pytest.fixture
def mqtt_client(device: OasisDevice) -> OasisMqttClient:
    """Return an MQTT client with the device registered and a mocked connection."""
    client = OasisMqttClient()
    client.register_device(device)
    client._client = MagicMock()
    client._client.subscribe = AsyncMock()
    client._client.publish = AsyncMock()
    client._connected_event.set()
    return client


def _message(status_name: str, payload: str) -> SimpleNamespace:
    """Return an incoming STATUS message."""
    return SimpleNamespace(
        topic=f"{SERIAL}/STATUS/{status_name}", payload=payload.encode()
    )


@pytest.mark.parametrize("status_name", ["OASIS_SPEED", "OASIS_SPEEED"])
async def test_ball_speed_status(
    mqtt_client: OasisMqttClient, device: OasisDevice, status_name: str
) -> None:
    """Ball speed is read from both the current and legacy (misspelled) topics."""
    await mqtt_client._handle_status_message(_message(status_name, "250"))

    assert device.ball_speed == 250


async def test_user_attached_status_not_warned(
    mqtt_client: OasisMqttClient, caplog: pytest.LogCaptureFixture
) -> None:
    """USERATTACHED is a known status topic and isn't logged as unknown."""
    await mqtt_client._handle_status_message(_message("USERATTACHED", "1"))

    assert "Unknown status" not in caplog.text


async def test_get_all_command(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """GETALL is sent with a trailing `=` like the app."""
    await mqtt_client.async_get_all(device)

    mqtt_client._client.publish.assert_awaited_once_with(
        f"{SERIAL}/COMMAND/CTL", b"GETALL=", qos=1
    )


def _suback(granted: bool, count: int = len(STATUS_TOPICS), v5: bool = False) -> list:
    """Return the SUBACK result for `count` topics, all granted or all rejected."""
    if v5:
        code = ReasonCode(PacketTypes.SUBACK, identifier=1 if granted else 0x87)
        return [code] * count
    return [1 if granted else 0x80] * count


@pytest.mark.parametrize("v5", [False, True], ids=["mqttv311", "mqttv5"])
async def test_subscribe_success(mqtt_client: OasisMqttClient, v5: bool) -> None:
    """Each STATUS topic is subscribed to explicitly, as the broker's ACL requires."""
    mqtt_client._client.subscribe.return_value = _suback(True, v5=v5)

    await mqtt_client._subscribe_serial(SERIAL)

    mqtt_client._client.subscribe.assert_awaited_once_with(
        [(f"{SERIAL}/STATUS/{name}", 1) for name in STATUS_TOPICS]
    )
    assert all(
        "#" not in topic and "+" not in topic
        for topic, _ in mqtt_client._client.subscribe.call_args.args[0]
    )
    assert SERIAL in mqtt_client._subscribed_serials


async def test_subscribe_partly_rejected(
    mqtt_client: OasisMqttClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Topics the ACL doesn't list are skipped; the rest still count."""
    mqtt_client._client.subscribe.return_value = [0x80] + _suback(
        True, len(STATUS_TOPICS) - 1
    )

    await mqtt_client._subscribe_serial(SERIAL)

    assert SERIAL in mqtt_client._subscribed_serials
    assert "Broker rejected" not in "".join(
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    )


@pytest.mark.parametrize("v5", [False, True], ids=["mqttv311", "mqttv5"])
async def test_subscribe_rejected(
    mqtt_client: OasisMqttClient, caplog: pytest.LogCaptureFixture, v5: bool
) -> None:
    """A rejected subscription isn't recorded, so it's retried on reconnect."""
    mqtt_client._client.subscribe.return_value = _suback(False, v5=v5)

    await mqtt_client._subscribe_serial(SERIAL)

    assert SERIAL not in mqtt_client._subscribed_serials
    assert f"Broker rejected subscription to {SERIAL} status topics" in caplog.text


async def test_subscribe_timeout_warns(
    mqtt_client: OasisMqttClient, caplog: pytest.LogCaptureFixture
) -> None:
    """A subscription that fails is a warning, and still restarts the connection."""
    mqtt_client._client.subscribe.side_effect = aiomqtt.MqttError("Operation timed out")

    with pytest.raises(aiomqtt.MqttError):
        await mqtt_client._subscribe_serial(SERIAL)

    assert SERIAL not in mqtt_client._subscribed_serials
    assert [
        record.levelno
        for record in caplog.records
        if record.getMessage()
        == f"Failed to subscribe to {SERIAL} status topics: Operation timed out"
    ] == [logging.WARNING]


async def test_unsubscribe(mqtt_client: OasisMqttClient) -> None:
    """Unsubscribing removes each of the device's STATUS topics."""
    mqtt_client._client.subscribe.return_value = _suback(True)
    mqtt_client._client.unsubscribe = AsyncMock()
    await mqtt_client._subscribe_serial(SERIAL)

    await mqtt_client._unsubscribe_serial(SERIAL)

    mqtt_client._client.unsubscribe.assert_awaited_once_with(
        [f"{SERIAL}/STATUS/{name}" for name in STATUS_TOPICS]
    )
    assert SERIAL not in mqtt_client._subscribed_serials


async def test_disconnect_logs_reason(
    device: OasisDevice, caplog: pytest.LogCaptureFixture
) -> None:
    """The underlying reason is logged, not aiomqtt's generic wrapper message."""
    client = OasisMqttClient()
    client.register_device(device)

    async def _messages() -> AsyncIterator[aiomqtt.Message]:
        client._stop_event.set()
        raise aiomqtt.MqttError("Disconnected during message iteration") from (
            aiomqtt.MqttError("The connection was lost.")
        )
        yield

    connection = MagicMock(subscribe=AsyncMock(), publish=AsyncMock())
    connection.messages = _messages()
    mqtt = MagicMock()
    mqtt.return_value.__aenter__ = AsyncMock(return_value=connection)
    mqtt.return_value.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("aiomqtt.Client", mqtt),
        caplog.at_level(logging.INFO),
    ):
        await client._mqtt_loop("user", AsyncMock(return_value="token"))

    assert [
        record.levelno
        for record in caplog.records
        if record.getMessage() == "MQTT connection error: The connection was lost."
    ] == [logging.INFO]


async def test_unexpected_error_warns(
    device: OasisDevice, caplog: pytest.LogCaptureFixture
) -> None:
    """An error that isn't a dropped connection is a warning, even when connected."""
    client = OasisMqttClient()
    client.register_device(device)

    async def _messages() -> AsyncIterator[aiomqtt.Message]:
        client._stop_event.set()
        raise IndexError("list index out of range")
        yield

    connection = MagicMock(subscribe=AsyncMock(), publish=AsyncMock())
    connection.messages = _messages()
    mqtt = MagicMock()
    mqtt.return_value.__aenter__ = AsyncMock(return_value=connection)
    mqtt.return_value.__aexit__ = AsyncMock(return_value=False)

    with patch("aiomqtt.Client", mqtt):
        await client._mqtt_loop("user", AsyncMock(return_value="token"))

    assert [
        record.levelno
        for record in caplog.records
        if record.getMessage() == "MQTT connection error: list index out of range"
    ] == [logging.WARNING]


async def test_failed_connection_warns(
    device: OasisDevice, caplog: pytest.LogCaptureFixture
) -> None:
    """Failing to connect at all is logged as a warning."""
    client = OasisMqttClient()
    client.register_device(device)

    def _fail(*_: object) -> None:
        client._stop_event.set()
        raise aiomqtt.MqttError("Connection refused")

    mqtt = MagicMock()
    mqtt.return_value.__aenter__ = AsyncMock(side_effect=_fail)

    with patch("aiomqtt.Client", mqtt):
        await client._mqtt_loop("user", AsyncMock(return_value="token"))

    assert [
        record.levelno
        for record in caplog.records
        if record.getMessage() == "MQTT connection error: Connection refused"
    ] == [logging.WARNING]


async def test_retry_now_skips_backoff(
    device: OasisDevice, caplog: pytest.LogCaptureFixture
) -> None:
    """Failures back off and warn once; retry_now cuts the wait short."""
    client = OasisMqttClient()
    client.register_device(device)
    attempts = 0

    def _fail(*_: object) -> None:
        nonlocal attempts
        attempts += 1
        raise aiomqtt.MqttError("Connection refused")

    async def _wait_for_attempt(count: int) -> None:
        async with asyncio.timeout(2):
            while attempts < count:
                await asyncio.sleep(0.01)

    mqtt = MagicMock()
    mqtt.return_value.__aenter__ = AsyncMock(side_effect=_fail)

    with patch("aiomqtt.Client", mqtt), caplog.at_level(logging.INFO):
        client.start("user", AsyncMock(return_value="token"))
        try:
            await _wait_for_attempt(1)

            # Waiting out the 4s backoff, so nothing happens on its own
            await asyncio.sleep(0.1)
            assert attempts == 1

            client.retry_now()
            await _wait_for_attempt(2)
        finally:
            await client.async_close()

    errors = [
        record.levelno
        for record in caplog.records
        if record.getMessage() == "MQTT connection error: Connection refused"
    ]
    assert errors == [logging.WARNING, logging.INFO]
    # retry_now doesn't reset the backoff: the next wait is still doubled
    assert [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("Disconnected from broker")
    ] == [
        "Disconnected from broker, retrying in 4.0s",
        "Disconnected from broker, retrying in 8.0s",
    ]


@pytest.mark.parametrize(("legacy", "refreshed"), [(True, True), (False, False)])
async def test_resubscribe_refreshes_legacy_ble_devices(
    mqtt_client: OasisMqttClient,
    device: OasisDevice,
    legacy: bool,
    refreshed: bool,
) -> None:
    """Legacy BLE firmware relies on MQTT for status, so it's refreshed on reconnect."""
    device.update_from_status_dict({"mac_address": "aa", "software_version": "3.54"})
    device.attach_client(MagicMock(legacy_firmware=legacy))
    mqtt_client._client.subscribe.return_value = [0]

    await mqtt_client._resubscribe_all()

    assert (
        call(f"{SERIAL}/COMMAND/CTL", b"GETALL=", qos=1)
        in mqtt_client._client.publish.mock_calls
    ) is refreshed


async def test_device_last_seen_only_once_it_publishes(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """The broker connection alone doesn't mean the device has been seen."""
    listener = MagicMock()
    mqtt_client.add_connection_listener(listener)
    assert mqtt_client.last_seen(device) is None

    await mqtt_client._handle_status_message(_message("USERATTACHED", "1"))

    first = mqtt_client.last_seen(device)
    assert first is not None
    listener.assert_called_once()

    # Later messages move it forward without notifying again
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    assert mqtt_client.last_seen(device) >= first
    listener.assert_called_once()

    mqtt_client._connected_event.clear()
    assert mqtt_client.last_seen(device) is None


async def test_message_after_ble_lost_access_notifies(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """A message newer than BLE's lost-access report changes reachability."""
    listener = MagicMock()
    mqtt_client.add_connection_listener(listener)
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.reset_mock()

    # Nothing changes while the device keeps publishing
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.assert_not_called()

    # BLE reports remote access lost, then MQTT hears from the device again
    device.update_from_status_dict(
        {"remote_access": "inactive", "remote_access_updated": datetime.now(UTC)}
    )
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.assert_called_once()


async def test_bottom_led_status(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """The bottom LED strip of dual-LED models is read from its own topics."""
    for status_name, payload in (
        ("LED_EFFECT2", "3"),
        ("LED_EFFECT_COLOR2", "2"),
        ("LED_SPEED2", "-10"),
        ("LED_BRIGHTNESS2", "80"),
        ("LED_EFFECT_PARAM2", "#ff0000"),
    ):
        # Subscribed by name, since the broker rejects a wildcard
        assert status_name in STATUS_TOPICS
        await mqtt_client._handle_status_message(_message(status_name, payload))

    assert device.has_dual_led
    assert device.led2_effect == "3"
    assert device.led2_color_id == "2"
    assert device.led2_speed == -10
    assert device.led2_brightness == 80
    assert device.led2_color == "#ff0000"
    # The main strip is unaffected
    assert device.brightness == 0


@pytest.mark.parametrize(("zone", "command"), [(1, "WRILED"), (2, "WRILED2")])
async def test_led_command(
    mqtt_client: OasisMqttClient, device: OasisDevice, zone: int, command: str
) -> None:
    """Each LED strip is set with its own command."""
    await mqtt_client.async_send_led_command(device, "3", "#ff0000", 10, 0, zone=zone)

    mqtt_client._client.publish.assert_awaited_once_with(
        f"{SERIAL}/COMMAND/CTL", f"{command}=3;0;#ff0000;10;0".encode(), qos=1
    )


async def test_retained_message_not_live(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """A message the broker replays on subscribing doesn't show the device is live."""
    retained = _message("OASIS_STATUS", "4")
    retained.retain = True
    await mqtt_client._handle_status_message(retained)
    assert mqtt_client.last_seen(device) is not None
    assert mqtt_client.last_live_seen(device) is None

    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    assert mqtt_client.last_live_seen(device) is not None


async def test_live_message_after_retained_notifies(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """A live message right after a retained one shows the device is connected."""
    retained = _message("OASIS_STATUS", "4")
    retained.retain = True
    await mqtt_client._handle_status_message(retained)

    listener = MagicMock()
    mqtt_client.add_connection_listener(listener)
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.assert_called_once()


async def test_live_message_after_ble_report_notifies(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """The first live message since a Bluetooth report is passed on.

    Even if a retained message was replayed in between, e.g. on resubscribing.
    """
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    device.update_from_status_dict({"remote_access_updated": datetime.now(UTC)})
    retained = _message("OASIS_STATUS", "4")
    retained.retain = True
    await mqtt_client._handle_status_message(retained)

    listener = MagicMock()
    mqtt_client.add_connection_listener(listener)
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.assert_called_once()

    # Not every message after it
    await mqtt_client._handle_status_message(_message("OASIS_STATUS", "4"))
    listener.assert_called_once()


async def test_live_seen_recorded_before_status_update(
    mqtt_client: OasisMqttClient, device: OasisDevice
) -> None:
    """Listeners of a status update see the message as live evidence."""
    seen_by_listener = []
    device.add_update_listener(
        lambda: seen_by_listener.append(mqtt_client.last_live_seen(device))
    )

    await mqtt_client._handle_status_message(_message("LED_BRIGHTNESS", "42"))

    assert seen_by_listener
    assert seen_by_listener[-1] is not None
