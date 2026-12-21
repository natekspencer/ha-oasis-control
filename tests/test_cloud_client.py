"""Tests for the Oasis cloud client login helpers."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

from aiohttp import ClientError
from freezegun import freeze_time
import pytest

from custom_components.oasis_mini.pyoasiscontrol import (
    OasisCloudClient,
    UnauthenticatedError,
)
from custom_components.oasis_mini.pyoasiscontrol.const import BUNDLED_LED_EFFECTS
from homeassistant.util import dt as dt_util

FULL_CHALLENGE = {
    "login_id": "abc123",
    "code": "123456",
    "poll_secret": "s3cr3t",
    "expires_at": "2026-10-20T06:31:11.000000Z",
    "qr_payload": "https://app.grounded.so/app-scheme/?page=login-validation",
}


async def test_start_login_returns_challenge() -> None:
    """A complete challenge is returned unchanged."""
    client = OasisCloudClient()
    client._async_request = AsyncMock(return_value=FULL_CHALLENGE)

    assert await client.async_start_login("user@example.com", "pw") == FULL_CHALLENGE


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        {"poll_secret": "s3cr3t"},
        {k: v for k, v in FULL_CHALLENGE.items() if k != "qr_payload"},
        {k: v for k, v in FULL_CHALLENGE.items() if k != "login_id"},
        {**FULL_CHALLENGE, "code": ""},
    ],
)
async def test_start_login_rejects_incomplete_challenge(response: object) -> None:
    """A response missing any field the flow uses is treated as a failed login."""
    client = OasisCloudClient()
    client._async_request = AsyncMock(return_value=response)

    with pytest.raises(UnauthenticatedError):
        await client.async_start_login("user@example.com", "pw")


async def test_check_login_stores_token_when_approved() -> None:
    """An approved check stores the issued access token on the client."""
    client = OasisCloudClient()
    client._async_request = AsyncMock()  # unused; guard against real requests
    client.session.request = AsyncMock(  # type: ignore[attr-defined]
        return_value=_json_response({"authenticated": True, "access_token": "tok"})
    )

    result = await client.async_check_login("abc123", "s3cr3t")

    assert result["authenticated"] is True
    assert client.access_token == "tok"
    await client.async_close()


def _json_response(payload: dict) -> AsyncMock:
    """Return a fake aiohttp response carrying a JSON body."""
    response = AsyncMock()
    response.content_type = "application/json"
    response.json = AsyncMock(return_value=payload)
    return response


async def test_refresh_led_effects() -> None:
    """LED effects start from the bundled list and refresh at most once a day."""
    client = OasisCloudClient(access_token="token")
    assert client.led_effects == BUNDLED_LED_EFFECTS

    cloud = [{"code": "99", "name": "New Effect", "allows_custom_color": False}]
    client.async_get_led_effects = AsyncMock(return_value=cloud)
    assert await client.async_refresh_led_effects()
    assert client.led_effects == {
        "0": {"name": "Solid", "allows_custom_color": True},
        "99": {"name": "New Effect", "allows_custom_color": False},
    }

    # Not fetched again within a day
    assert not await client.async_refresh_led_effects()
    client.async_get_led_effects.assert_awaited_once()

    with freeze_time(dt_util.utcnow() + timedelta(days=1, minutes=1)):
        assert not await client.async_refresh_led_effects()
    assert client.async_get_led_effects.await_count == 2


async def test_refresh_led_effects_invalid() -> None:
    """An invalid response keeps the current list."""
    client = OasisCloudClient(access_token="token")
    client.async_get_led_effects = AsyncMock(return_value=[])
    with pytest.raises(ValueError):
        await client.async_refresh_led_effects()
    assert client.led_effects == BUNDLED_LED_EFFECTS


@pytest.mark.parametrize(
    "error", [ClientError(), TimeoutError(), asyncio.CancelledError()]
)
async def test_refresh_led_effects_retried_after_failure(error: BaseException) -> None:
    """A failed refresh is tried again after an hour rather than a day."""
    client = OasisCloudClient(access_token="token")
    client.async_get_led_effects = AsyncMock(side_effect=error)
    with pytest.raises(type(error)):
        await client.async_refresh_led_effects()

    client.async_get_led_effects = AsyncMock(
        return_value=[{"code": "99", "name": "New Effect"}]
    )
    with freeze_time(dt_util.utcnow() + timedelta(minutes=30)):
        assert not await client.async_refresh_led_effects()
    with freeze_time(dt_util.utcnow() + timedelta(hours=1, minutes=1)):
        assert await client.async_refresh_led_effects()
    assert "99" in client.led_effects
