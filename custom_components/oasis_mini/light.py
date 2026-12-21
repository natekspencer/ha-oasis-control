"""Oasis device light entity."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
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

from . import (
    OasisDeviceConfigEntry,
    setup_dual_led_entities,
    setup_platform_from_coordinator,
)
from .entity import OasisDeviceEntity
from .pyoasiscontrol import OasisDevice
from .pyoasiscontrol.device import OasisLed
from .pyoasiscontrol.utils import UNKNOWN_LED_EFFECT, UNKNOWN_LED_EFFECT_PATTERN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OasisDeviceConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Oasis device lights using config entry."""

    coordinator = entry.runtime_data

    def make_entities(new_devices: list[OasisDevice]):
        """
        Create OasisDeviceLightEntity instances for each provided Oasis device.

        The main LED strip's light is returned; the bottom strip's light of dual-LED
        models is added separately, as a device may only be known to have one later.

        Parameters:
            new_devices (list[OasisDevice]): Devices to wrap as light entities.

        Returns:
            list[OasisDeviceLightEntity]: A list of light entity instances corresponding to the input devices.
        """
        setup_dual_led_entities(
            entry,
            async_add_entities,
            new_devices,
            lambda device: [
                OasisDeviceLightEntity(coordinator, device, BOTTOM_LED_DESCRIPTOR)
            ],
        )
        return [
            OasisDeviceLightEntity(
                coordinator,
                device,
                TOP_LED_DESCRIPTOR if device.has_dual_led else LED_DESCRIPTOR,
            )
            for device in new_devices
        ]

    setup_platform_from_coordinator(entry, async_add_entities, make_entities)


@dataclass(frozen=True, kw_only=True)
class OasisLightEntityDescription(LightEntityDescription):
    """Oasis light entity description.

    Attributes:
        zone: LED strip the light controls: 1 for the main (top) strip, 2 for the
            bottom strip of dual-LED models.
    """

    zone: int = 1


LED_DESCRIPTOR = OasisLightEntityDescription(key="led", translation_key="led")
# The main strip of a dual-LED model; the same entity, only named for its position
TOP_LED_DESCRIPTOR = OasisLightEntityDescription(key="led", translation_key="led_top")
BOTTOM_LED_DESCRIPTOR = OasisLightEntityDescription(
    key="led2", translation_key="led_bottom", zone=2
)


class OasisDeviceLightEntity(OasisDeviceEntity, LightEntity):
    """Oasis device light entity."""

    _attr_supported_features = LightEntityFeature.EFFECT
    entity_description: OasisLightEntityDescription

    @property
    def led(self) -> OasisLed:
        """Return the state of the LED strip this light controls."""
        return self.device.led(self.entity_description.zone)

    @property
    def _effects(self) -> dict[str, dict[str, Any]]:
        """Return the known LED effects by code."""
        return self.coordinator.cloud_client.led_effects

    def _effect_name(self, code: str) -> str:
        """Return an effect's name, or a placeholder for codes not in the list."""
        if effect := self._effects.get(code):
            return effect["name"]
        return UNKNOWN_LED_EFFECT.format(code)

    def _effect_code(self, name: str) -> str | None:
        """Return the code for an effect name, including placeholder names."""
        for code, effect in self._effects.items():
            if effect["name"] == name:
                return code
        if match := UNKNOWN_LED_EFFECT_PATTERN.fullmatch(name):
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
        return value_to_brightness(scale, self.led.brightness)

    @property
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        if not self._allows_custom_color(self.led.effect):
            return ColorMode.BRIGHTNESS
        return ColorMode.RGB

    @property
    def effect(self) -> str:
        """Return the current effect."""
        return self._effect_name(self.led.effect)

    @property
    def effect_list(self) -> list[str]:
        """Return the list of supported effects, including an unlisted current one."""
        effects = [effect["name"] for effect in self._effects.values()]
        if self.led.effect not in self._effects:
            effects.append(self.effect)
        return effects

    @property
    def is_on(self) -> bool:
        """Return True if entity is on."""
        return self.led.brightness > 0

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color value [int, int, int]."""
        if not (color := self.led.color):
            return None
        return rgb_hex_to_rgb_list(color.replace("#", ""))

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Flag supported color modes."""
        return {ColorMode.RGB}

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.device.async_set_led(brightness=0, zone=self.entity_description.zone)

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
                    When omitted, uses the strip's last non-zero brightness.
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
            brightness = self.led.brightness_on

        if color := kwargs.get(ATTR_RGB_COLOR):
            color = f"#{color_rgb_to_hex(*color)}"

        if led_effect := kwargs.get(ATTR_EFFECT):
            led_effect = self._effect_code(led_effect)

        code = led_effect or self.led.effect
        if color and not self._allows_custom_color(code):
            _LOGGER.info(
                "%s: the %s effect sets its own colors, so the requested color "
                "will only be shown once an effect that supports custom colors "
                "is selected",
                self.entity_id,
                self._effect_name(code),
            )

        await self.device.async_set_led(
            brightness=brightness,
            color=color,
            led_effect=led_effect,
            zone=self.entity_description.zone,
        )
