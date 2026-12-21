"""Tests for the availability shared by Oasis entities."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.oasis_mini.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import homeassistant.util.dt as dt_util

from .common import MockConfigEntry
from .conftest import SERIAL_NUMBER

# Entities that show the table's state, and ones about reaching it or from the cloud
STATE_ENTITIES = (("light", "led"), ("select", "autoplay"))
ALWAYS_AVAILABLE = (
    ("binary_sensor", "responding"),
    ("sensor", "connection"),
    ("update", "software"),
    ("button", "reboot"),
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up a platform of each kind of entity."""
    return [
        Platform.LIGHT,
        Platform.SELECT,
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
        Platform.UPDATE,
        Platform.BUTTON,
    ]


@pytest.fixture(autouse=True)
def latest_software(mock_cloud_client: MagicMock) -> None:
    """Let the update entity look up the latest firmware."""
    mock_cloud_client.async_get_latest_software_details = AsyncMock(return_value=None)


def _state(hass: HomeAssistant, platform: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{SERIAL_NUMBER}-{key}"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    return state.state


async def _set_responding(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
    responding: bool,
) -> None:
    """Have the table be heard from over the cloud, or go quiet."""
    mock_mqtt_client.last_seen.return_value = dt_util.utcnow() if responding else None
    init_integration.runtime_data._async_check_liveness()
    await hass.async_block_till_done()


async def test_unavailable_while_not_responding(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """The table's state isn't shown while it can't be current, e.g. while offline."""
    for platform, key in STATE_ENTITIES + ALWAYS_AVAILABLE:
        assert _state(hass, platform, key) != STATE_UNAVAILABLE

    await _set_responding(hass, init_integration, mock_mqtt_client, False)
    for platform, key in STATE_ENTITIES:
        assert _state(hass, platform, key) == STATE_UNAVAILABLE
    # These still show how the table is reached, and what the cloud reports
    for platform, key in ALWAYS_AVAILABLE:
        assert _state(hass, platform, key) != STATE_UNAVAILABLE

    await _set_responding(hass, init_integration, mock_mqtt_client, True)
    for platform, key in STATE_ENTITIES:
        assert _state(hass, platform, key) != STATE_UNAVAILABLE


async def test_availability_restored_after_other_update(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mqtt_client: MagicMock,
) -> None:
    """A table that answers again is shown, even if another update hid it first."""
    coordinator = init_integration.runtime_data
    await _set_responding(hass, init_integration, mock_mqtt_client, True)

    # Goes quiet, and another update shows that before the liveness check runs
    mock_mqtt_client.last_seen.return_value = None
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert _state(hass, "light", "led") == STATE_UNAVAILABLE

    # Answers again without a change in its state, so nothing else notifies
    mock_mqtt_client.last_seen.return_value = dt_util.utcnow()
    coordinator._async_check_liveness()
    await hass.async_block_till_done()
    assert _state(hass, "light", "led") != STATE_UNAVAILABLE
