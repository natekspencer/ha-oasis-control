"""Tests for the Oasis utilities."""

from __future__ import annotations

import pytest

from custom_components.oasis_mini.pyoasiscontrol.utils import (
    get_image_url_from_track,
    parse_led_effects,
)

PATH_DRAW = "0-1000/128"


@pytest.mark.parametrize(
    ("file_lines", "progress", "frame"),
    [
        (68850, 68850, 1376),  # Line count is a multiple of 50, so no frame 1377
        (68850, 68849, 1376),
        (20038, 20038, 400),
        (None, 100, 2),
        (-5, 100, 2),  # Invalid line counts are ignored
    ],
)
def test_image_url_frame(file_lines: int | None, progress: int, frame: int) -> None:
    """The frame never goes past the last one the track has."""
    track = {"path_draw": PATH_DRAW, "file_lines": file_lines}

    url = get_image_url_from_track(track, progress)

    assert url == f"https://app.grounded.so/uploads/{PATH_DRAW}/{frame}.webp"


def test_parse_led_effects() -> None:
    """Effects are keyed by code, with Solid first and the rest sorted by name."""
    assert parse_led_effects(
        [
            {"code": 26, "name": "Flickering Candles", "allows_custom_color": False},
            {"code": "4", "name": "Sinelon", "allows_custom_color": 1},
            {"code": "9", "name": "Sparkle"},
            {"code": "3", "name": "Confetti", "allows_custom_color": 0},
        ]
    ) == {
        "0": {"name": "Solid", "allows_custom_color": True},
        "3": {"name": "Confetti", "allows_custom_color": False},
        "4": {"name": "Sinelon", "allows_custom_color": True},
        "9": {"name": "Sparkle", "allows_custom_color": True},
        "26": {"name": "Flickering Candles", "allows_custom_color": False},
    }


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"code": "1"},
        ["Rainbow"],
        [{"code": "x", "name": "Bad"}],
        [{"code": "1"}],
        [{"code": "²", "name": "Superscript"}],
    ],
)
def test_parse_led_effects_invalid(data: object) -> None:
    """Unexpected effect lists are rejected."""
    with pytest.raises(ValueError, match="Unexpected LED effect"):
        parse_led_effects(data)


def test_parse_led_effects_order_and_bundled_format() -> None:
    """Records keyed by code parse the same, in the app's order."""
    records = {
        "9": {"code": "9", "name": "sparkle"},
        "0": {"code": "0", "name": "Not Solid", "allows_custom_color": False},
        "1": {"code": "1", "name": "Rainbow", "allows_custom_color": False},
    }
    effects = parse_led_effects(records)
    assert list(effects) == ["0", "1", "9"]
    assert effects["0"] == {"name": "Solid", "allows_custom_color": True}
    assert parse_led_effects(list(records.values())) == effects


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (
            [{"code": "1", "name": "Rainbow"}, {"code": "1", "name": "Glitter"}],
            "Repeated LED effect code",
        ),
        (
            [{"code": "1", "name": "Rainbow"}, {"code": "2", "name": "rainbow"}],
            "Repeated LED effect name",
        ),
        ([{"code": "1", "name": "Solid"}], "Repeated LED effect name"),
        ([{"code": "1", "name": "Effect 48"}], "Unexpected LED effect name"),
        ([{"code": "1", "name": "Rain\n::warning::x"}], "Unexpected LED effect name"),
        ([{"code": "1", "name": "Rain\tbow"}], "Unexpected LED effect name"),
        ([{"code": "1", "name": "  "}], "Unexpected LED effect name"),
        ([{"code": "1", "name": 5}], "Unexpected LED effect name"),
        (
            [{"code": "0"}, {"code": "1", "name": "Rainbow"}],
            "Unexpected LED effect name",
        ),
    ],
    ids=[
        "repeated_code",
        "repeated_name",
        "named_solid",
        "placeholder_name",
        "line_break",
        "control_character",
        "blank_name",
        "not_text",
        "unnamed_solid",
    ],
)
def test_parse_led_effects_ambiguous_or_unsafe(data: object, match: str) -> None:
    """Names select effects and are logged, so they must be unique and plain."""
    with pytest.raises(ValueError, match=match):
        parse_led_effects(data)


def test_parse_led_effects_cloud_solid() -> None:
    """A Solid effect listed by the cloud is replaced by the app's own."""
    effects = parse_led_effects(
        [{"code": "0", "name": "Solid"}, {"code": "1", "name": "Rainbow"}]
    )
    assert effects["0"] == {"name": "Solid", "allows_custom_color": True}
    assert list(effects) == ["0", "1"]
