"""Tests for the LED lights and speeds of dual-LED models."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.oasis_mini.pyoasiscontrol import OasisDevice
from homeassistant.components.light import ATTR_BRIGHTNESS, DOMAIN as LIGHT_DOMAIN
from homeassistant.components.number import ATTR_VALUE, DOMAIN as NUMBER_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    Platform,
)
from homeassistant.core import HomeAssistant

from .common import MockConfigEntry
from .conftest import SERIAL_NUMBER

# Bottom LED strip state, as reported by a dual-LED model
LED2_STATUS = {
    "led2_effect": "0",
    "led2_color_id": "0",
    "led2_speed": 10,
    "led2_brightness": 50,
    "led2_color": "#ff0000",
}


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up the light and number platforms."""
    return [Platform.LIGHT, Platform.NUMBER]


@pytest.fixture
def dual_led_model(mock_cloud_client: MagicMock) -> None:
    """Report the device's model as having two LED strips."""
    mock_cloud_client.async_get_devices.return_value = [
        {
            "serial_number": SERIAL_NUMBER,
            "name": "Oasis",
            "model": {"name": "Oasis Mini", "has_dual_led": True},
        }
    ]


async def test_single_led(hass: HomeAssistant, device: OasisDevice) -> None:
    """A device with a single LED strip has a single light and speed."""
    assert not device.has_dual_led
    assert hass.states.get("light.oasis_led").attributes[ATTR_FRIENDLY_NAME] == (
        "Oasis LED"
    )
    assert hass.states.get("number.oasis_led_speed") is not None
    assert hass.states.get("light.oasis_bottom_led") is None
    assert hass.states.get("number.oasis_bottom_led_speed") is None


@pytest.mark.usefixtures("dual_led_model")
async def test_dual_led_model(hass: HomeAssistant, device: OasisDevice) -> None:
    """A dual-LED model has a light and speed for each strip from the start."""
    assert device.has_dual_led
    assert hass.states.get("light.oasis_top_led").attributes[ATTR_FRIENDLY_NAME] == (
        "Oasis Top LED"
    )
    assert hass.states.get("number.oasis_top_led_speed") is not None
    assert hass.states.get("light.oasis_bottom_led") is not None
    assert hass.states.get("number.oasis_bottom_led_speed") is not None


async def test_bottom_led_added_once_reported(
    hass: HomeAssistant, device: OasisDevice, mock_mqtt_client: MagicMock
) -> None:
    """The bottom strip's entities are added once the device reports that strip."""
    assert hass.states.get("light.oasis_bottom_led") is None

    device.update_from_status_dict(LED2_STATUS, source=mock_mqtt_client)
    await hass.async_block_till_done()

    assert device.has_dual_led
    state = hass.states.get("light.oasis_bottom_led")
    assert state.state == STATE_ON
    assert state.attributes["rgb_color"] == (255, 0, 0)
    assert hass.states.get("number.oasis_bottom_led_speed").state == "10"
    # The main strip is unaffected
    assert hass.states.get("light.oasis_led").state == STATE_OFF

    # Later reports don't add them again
    device.update_from_status_dict({"led2_brightness": 0}, source=mock_mqtt_client)
    await hass.async_block_till_done()
    assert hass.states.get("light.oasis_bottom_led").state == STATE_OFF


@pytest.mark.usefixtures("dual_led_model")
async def test_bottom_led_commands(
    hass: HomeAssistant, device: OasisDevice, mock_mqtt_client: MagicMock
) -> None:
    """The bottom strip's entities control that strip."""
    mock_mqtt_client.async_send_led_command = AsyncMock()
    device.update_from_status_dict(LED2_STATUS, source=mock_mqtt_client)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "light.oasis_bottom_led", ATTR_BRIGHTNESS: 255},
        blocking=True,
    )
    mock_mqtt_client.async_send_led_command.assert_awaited_once_with(
        device, "0", "#ff0000", 10, device.brightness_max, zone=2
    )

    mock_mqtt_client.async_send_led_command.reset_mock()
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {ATTR_ENTITY_ID: "number.oasis_bottom_led_speed", ATTR_VALUE: -20},
        blocking=True,
    )
    mock_mqtt_client.async_send_led_command.assert_awaited_once_with(
        device, "0", "#ff0000", -20, 50, zone=2
    )


async def test_bottom_led_added_when_cloud_reports_it(
    hass: HomeAssistant,
    device: OasisDevice,
    mock_cloud_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """The bottom strip's entities are added once the cloud model says it has one."""
    assert hass.states.get("light.oasis_bottom_led") is None

    mock_cloud_client.async_get_devices.return_value = [
        {
            "serial_number": SERIAL_NUMBER,
            "name": "Oasis",
            "model": {"name": "Oasis Mini", "has_dual_led": True},
        }
    ]
    await init_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("light.oasis_bottom_led") is not None
