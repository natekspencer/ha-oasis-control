"""Oasis device light entity."""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.color import (
    brightness_to_value,
    color_rgb_to_hex,
    rgb_hex_to_rgb_list,
    value_to_brightness,
)

from . import OasisDeviceConfigEntry, setup_platform_from_coordinator
from .entity import OasisDeviceEntity
from .pyoasiscontrol import OasisDevice

_LOGGER = logging.getLogger(__name__)

UNKNOWN_EFFECT = "Effect {}"
UNKNOWN_EFFECT_PATTERN = re.compile(r"Effect (\d+)")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OasisDeviceConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Oasis device lights using config entry."""

    def make_entities(new_devices: list[OasisDevice]):
        """
        Create OasisDeviceLightEntity instances for each provided Oasis device.

        Parameters:
            new_devices (list[OasisDevice]): Devices to wrap as light entities.

        Returns:
            list[OasisDeviceLightEntity]: A list of light entity instances corresponding to the input devices.
        """
        return [
            OasisDeviceLightEntity(entry.runtime_data, device, DESCRIPTOR)
            for device in new_devices
        ]

    setup_platform_from_coordinator(entry, async_add_entities, make_entities)


DESCRIPTOR = LightEntityDescription(key="led", translation_key="led")


class OasisDeviceLightEntity(OasisDeviceEntity, LightEntity):
    """Oasis device light entity."""

    _attr_supported_features = LightEntityFeature.EFFECT

    @property
    def _effects(self) -> dict[str, dict[str, Any]]:
        """Return the known LED effects by code."""
        return self.coordinator.cloud_client.led_effects

    def _effect_name(self, code: str) -> str:
        """Return an effect's name, or a placeholder for codes not in the list."""
        if effect := self._effects.get(code):
            return effect["name"]
        return UNKNOWN_EFFECT.format(code)

    def _effect_code(self, name: str) -> str | None:
        """Return the code for an effect name, including placeholder names."""
        for code, effect in self._effects.items():
            if effect["name"] == name:
                return code
        if match := UNKNOWN_EFFECT_PATTERN.fullmatch(name):
            return match.group(1)
        return None

    def _allows_custom_color(self, code: str) -> bool:
        """Return whether an effect shows the chosen color; unknown ones are assumed to."""
        return self._effects.get(code, {}).get("allows_custom_color", True)

    @property
    def brightness(self) -> int:
        """
        Get the light's brightness on a 0-255 scale.

        Returns:
            int: Brightness value between 0 and 255.
        """
        scale = (1, self.device.brightness_max)
        return value_to_brightness(scale, self.device.brightness)

    @property
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        if not self._allows_custom_color(self.device.led_effect):
            return ColorMode.BRIGHTNESS
        return ColorMode.RGB

    @property
    def effect(self) -> str:
        """Return the current effect."""
        return self._effect_name(self.device.led_effect)

    @property
    def effect_list(self) -> list[str]:
        """Return the list of supported effects, including an unlisted current one."""
        effects = [effect["name"] for effect in self._effects.values()]
        if self.device.led_effect not in self._effects:
            effects.append(self.effect)
        return effects

    @property
    def is_on(self) -> bool:
        """Return True if entity is on."""
        return self.device.brightness > 0

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color value [int, int, int]."""
        if not self.device.color:
            return None
        return rgb_hex_to_rgb_list(self.device.color.replace("#", ""))

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Flag supported color modes."""
        return {ColorMode.RGB}

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.device.async_set_led(brightness=0)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """
        Turn the light on and set its LED state.

        Processes optional keyword arguments to compute the device-specific LED
        parameters, then updates the device's LEDs with the resulting brightness, color,
        and effect.

        Parameters:
            kwargs: Optional control parameters recognized by the method:
                ATTR_BRIGHTNESS (int): Brightness in the 0-255 Home Assistant scale. When provided,
                    it is converted and rounded up to the device's brightness scale (1..device.brightness_max).
                    When omitted, uses self.device.brightness_on (last non-zero brightness).
                ATTR_RGB_COLOR (tuple[int, int, int]): RGB tuple (R, G, B). When provided, it is
                    converted to a hex color string prefixed with '#'.
                ATTR_EFFECT (str): Human-readable effect name. When provided, it is mapped to the
                    device's internal effect key; if no mapping exists, `None` is used.

        Side effects:
            Updates the underlying device LED state with the computed `brightness`, `color`, and `led_effect`.
        """
        if brightness := kwargs.get(ATTR_BRIGHTNESS):
            scale = (1, self.device.brightness_max)
            brightness = math.ceil(brightness_to_value(scale, brightness))
        else:
            brightness = self.device.brightness_on

        if color := kwargs.get(ATTR_RGB_COLOR):
            color = f"#{color_rgb_to_hex(*color)}"

        if led_effect := kwargs.get(ATTR_EFFECT):
            led_effect = self._effect_code(led_effect)

        code = led_effect or self.device.led_effect
        if color and not self._allows_custom_color(code):
            _LOGGER.info(
                "%s: the %s effect sets its own colors, so the requested color "
                "will only be shown once an effect that supports custom colors "
                "is selected",
                self.entity_id,
                self._effect_name(code),
            )

        await self.device.async_set_led(
            brightness=brightness, color=color, led_effect=led_effect
        )
