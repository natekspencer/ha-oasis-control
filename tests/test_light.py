"""Tests for the Oasis LED light."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
import pytest

from custom_components.oasis_mini.pyoasiscontrol import (
    OasisDevice,
    UnauthenticatedError,
)
from custom_components.oasis_mini.pyoasiscontrol.const import BUNDLED_LED_EFFECTS
from homeassistant.components.light import (
    ATTR_COLOR_MODE,
    ATTR_EFFECT,
    ATTR_EFFECT_LIST,
    ATTR_RGB_COLOR,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_ON, Platform
from homeassistant.core import HomeAssistant

from .common import MockConfigEntry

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


def test_bundled_effects() -> None:
    """The bundled effect list loads, with Solid allowing a custom color."""
    assert BUNDLED_LED_EFFECTS["0"] == {"name": "Solid", "allows_custom_color": True}
    assert not BUNDLED_LED_EFFECTS[FLICKERING_CANDLES]["allows_custom_color"]
    assert all(code.isdigit() for code in BUNDLED_LED_EFFECTS)
    names = [effect["name"] for effect in BUNDLED_LED_EFFECTS.values()]
    assert names[0] == "Solid"
    assert names[1:] == sorted(names[1:], key=str.lower)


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


async def test_unknown_effect(
    hass: HomeAssistant, device: OasisDevice, mock_mqtt_client: MagicMock
) -> None:
    """An effect from newer firmware is shown, listed and can be selected again."""
    mock_mqtt_client.async_send_led_command = AsyncMock()
    await _report(hass, device, mock_mqtt_client, led_effect="99")

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_EFFECT] == "Effect 99"
    assert state.attributes[ATTR_EFFECT_LIST][-1] == "Effect 99"
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.RGB

    # The table stays controllable while in that effect
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_EFFECT: "Effect 99"},
        blocking=True,
    )
    assert mock_mqtt_client.async_send_led_command.await_args.args[1] == "99"

    await _report(hass, device, mock_mqtt_client, led_effect="0")
    assert "Effect 99" not in hass.states.get(ENTITY_ID).attributes[ATTR_EFFECT_LIST]


async def test_invalid_effect_code(device: OasisDevice) -> None:
    """Effect codes must be numeric."""
    with pytest.raises(ValueError, match="Invalid led effect"):
        await device.async_set_led(led_effect="rainbow")


async def test_effects_refreshed_from_cloud(
    hass: HomeAssistant,
    device: OasisDevice,
    mock_cloud_client: MagicMock,
    mock_mqtt_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Effects added in the cloud are offered without an integration update."""
    await _report(hass, device, mock_mqtt_client, led_effect="99")
    assert hass.states.get(ENTITY_ID).attributes[ATTR_EFFECT] == "Effect 99"

    mock_cloud_client.led_effects = {
        **BUNDLED_LED_EFFECTS,
        "99": {"name": "Aurora Night", "allows_custom_color": False},
    }
    mock_cloud_client.async_refresh_led_effects.return_value = True
    await init_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_EFFECT] == "Aurora Night"
    assert state.attributes[ATTR_EFFECT_LIST].count("Aurora Night") == 1
    assert "Effect 99" not in state.attributes[ATTR_EFFECT_LIST]
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.BRIGHTNESS


async def test_effects_refresh_failure(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """The current effect list is kept if the cloud can't provide one."""
    mock_cloud_client.async_refresh_led_effects.side_effect = ClientError
    coordinator = init_integration.runtime_data
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert (
        "Flickering Candles"
        in (hass.states.get(ENTITY_ID).attributes[ATTR_EFFECT_LIST])
    )


@pytest.mark.parametrize(
    "error", [UnauthenticatedError(), TimeoutError()], ids=["rejected", "timeout"]
)
async def test_effects_refresh_rejected_or_slow(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    init_integration: MockConfigEntry,
    error: Exception,
) -> None:
    """A rejected or slow effect request neither fails the update nor starts reauth."""
    mock_cloud_client.async_refresh_led_effects.side_effect = error
    coordinator = init_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success
    assert not list(init_integration.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_effects_refresh_has_own_timeout(
    hass: HomeAssistant,
    device: OasisDevice,
    mock_cloud_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """A stalled effect request is given up on, and the update still runs."""
    stalled = asyncio.Event()

    async def _stall() -> bool:
        await stalled.wait()
        return True

    mock_cloud_client.async_refresh_led_effects.side_effect = _stall
    coordinator = init_integration.runtime_data
    with patch("custom_components.oasis_mini.coordinator.LED_EFFECTS_TIMEOUT", 0.01):
        await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert not stalled.is_set()


async def test_effects_refresh_outside_update_deadline(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """The effect request runs outside the update's deadline, so it can't fail it."""
    real_timeout = asyncio.timeout
    in_deadline = False

    @contextlib.asynccontextmanager
    async def _timeout(delay: float | None) -> AsyncIterator[None]:
        nonlocal in_deadline
        # Only the update's 30 second deadline is tracked
        outer = delay == 30
        if outer:
            in_deadline = True
        try:
            async with real_timeout(delay):
                yield
        finally:
            if outer:
                in_deadline = False

    refreshed_in_deadline: list[bool] = []

    async def _refresh() -> bool:
        refreshed_in_deadline.append(in_deadline)
        return False

    mock_cloud_client.async_refresh_led_effects.side_effect = _refresh
    coordinator = init_integration.runtime_data
    with patch("custom_components.oasis_mini.coordinator.asyncio.timeout", _timeout):
        await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert refreshed_in_deadline == [False]
