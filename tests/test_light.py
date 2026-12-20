"""Tests for the Oasis LED light."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.oasis_mini.pyoasiscontrol import OasisDevice
from custom_components.oasis_mini.pyoasiscontrol.const import (
    LED_EFFECTS,
    LED_EFFECTS_WITHOUT_CUSTOM_COLOR,
)
from homeassistant.components.light import (
    ATTR_COLOR_MODE,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
)
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_ON, Platform
from homeassistant.core import HomeAssistant

ENTITY_ID = "light.oasis_led"
FLICKERING_CANDLES = "26"


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up the light platform."""
    return [Platform.LIGHT]


async def _report(
    hass: HomeAssistant, device: OasisDevice, client: MagicMock, **status
) -> None:
    """Apply an LED status report from the device."""
    device.update_from_status_dict(
        {"brightness": 50, "color": "#ff0000", **status}, source=client
    )
    await hass.async_block_till_done()


def test_effects_without_custom_color_are_known() -> None:
    """Every effect flagged as setting its own colors is a known effect."""
    assert LED_EFFECTS_WITHOUT_CUSTOM_COLOR <= LED_EFFECTS.keys()
    assert "0" not in LED_EFFECTS_WITHOUT_CUSTOM_COLOR


async def test_custom_color_effect(
    hass: HomeAssistant, device: OasisDevice, mock_mqtt_client: MagicMock
) -> None:
    """An effect that uses the chosen color reports it."""
    await _report(hass, device, mock_mqtt_client, led_effect="0")

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_EFFECT] == "Solid"
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.RGB
    assert state.attributes[ATTR_RGB_COLOR] == (255, 0, 0)


async def test_effect_with_own_colors(
    hass: HomeAssistant, device: OasisDevice, mock_mqtt_client: MagicMock
) -> None:
    """An effect that sets its own colors doesn't report the chosen color."""
    await _report(hass, device, mock_mqtt_client, led_effect=FLICKERING_CANDLES)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_EFFECT] == "Flickering Candles"
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.BRIGHTNESS
    assert state.attributes[ATTR_RGB_COLOR] is None


async def test_color_with_own_colors_effect_logs(
    hass: HomeAssistant,
    device: OasisDevice,
    mock_mqtt_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Setting a color during an effect with its own colors is sent, but explained."""
    mock_mqtt_client.async_send_led_command = AsyncMock()
    await _report(hass, device, mock_mqtt_client, led_effect=FLICKERING_CANDLES)

    with caplog.at_level(logging.INFO):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_RGB_COLOR: (0, 0, 255)},
            blocking=True,
        )

    mock_mqtt_client.async_send_led_command.assert_awaited_once()
    assert mock_mqtt_client.async_send_led_command.await_args.args[1:3] == (
        FLICKERING_CANDLES,
        "#0000ff",
    )
    assert "Flickering Candles effect sets its own colors" in caplog.text


@pytest.mark.parametrize(
    ("current", "requested", "logged"),
    [
        ("0", None, False),
        (FLICKERING_CANDLES, "Solid", False),
        ("0", "Flickering Candles", True),
    ],
)
async def test_color_log_uses_requested_effect(
    hass: HomeAssistant,
    device: OasisDevice,
    mock_mqtt_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    current: str,
    requested: str | None,
    logged: bool,
) -> None:
    """The explanation depends on the effect the color is set with."""
    mock_mqtt_client.async_send_led_command = AsyncMock()
    await _report(hass, device, mock_mqtt_client, led_effect=current)

    data = {ATTR_ENTITY_ID: ENTITY_ID, ATTR_RGB_COLOR: (0, 0, 255)}
    if requested:
        data[ATTR_EFFECT] = requested
    with caplog.at_level(logging.INFO):
        await hass.services.async_call(
            LIGHT_DOMAIN, SERVICE_TURN_ON, data, blocking=True
        )

    assert ("sets its own colors" in caplog.text) is logged
