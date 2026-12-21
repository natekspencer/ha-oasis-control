"""Script to update the LED effect list from Grounded Labs."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

# Load the bundled library directly so the integration (and Home Assistant)
# isn't imported.
sys.path.insert(0, str(Path(__file__).parent / "custom_components" / "oasis_mini"))

from pyoasiscontrol import OasisCloudClient
from pyoasiscontrol.exceptions import UnauthenticatedError
from pyoasiscontrol.utils import parse_led_effects

from update_helpers import ACCESS_TOKEN, UpdateError, run_update

LED_EFFECTS_FILE = (
    Path(__file__).parent
    / "custom_components"
    / "oasis_mini"
    / "pyoasiscontrol"
    / "led_effects.json"
)

NO_CHANGES = "No LED effect changes"
DETAILS_ONLY = (
    "Updated effect details, such as icons or timestamps; no effect was added, "
    "removed or renamed, and custom color support is unchanged"
)


class UpdateLedEffectsError(UpdateError):
    """The LED effect update could not run."""


def literal(name: str) -> str:
    """Show a cloud-supplied name as inline code, so Markdown in it isn't rendered."""
    fence = "`" * (max(map(len, re.findall("`+", name)), default=0) + 1)
    pad = " " if name.startswith("`") or name.endswith("`") else ""
    return f"{fence}{pad}{name}{pad}{fence}"


def describe_changes(
    old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> list[str]:
    """List the changes between two effect lists, one line per change."""
    changes = []
    for code in sorted(old.keys() | new.keys(), key=int):
        before, after = old.get(code), new.get(code)
        if before is None:
            changes.append(f"Added {code}: {literal(after['name'])}")
        elif after is None:
            changes.append(f"Removed {code}: {literal(before['name'])}")
        else:
            if before["name"] != after["name"]:
                changes.append(
                    f"Renamed {code}: {literal(before['name'])} → {literal(after['name'])}"
                )
            if before["allows_custom_color"] != after["allows_custom_color"]:
                allows = (
                    "now allows" if after["allows_custom_color"] else "no longer allows"
                )
                changes.append(
                    f"{literal(after['name'])} ({code}) {allows} a custom color"
                )
    return changes


def read_effects() -> Any:
    """Read the bundled effect records, or None if they can't be read."""
    try:
        with open(LED_EFFECTS_FILE, encoding="utf8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return None


def write_effects(effects: dict[str, dict[str, Any]]) -> None:
    """Write the bundled effect records."""
    with open(LED_EFFECTS_FILE, "w", encoding="utf8") as file:
        json.dump(effects, file, indent=2, ensure_ascii=False)
        file.write("\n")


def write_summary(changes: list[str]) -> None:
    """Write the changes as a pull request body, if a path for it is set.

    Written even when nothing changed, since the workflow's pull request step
    always runs so it can close an update the cloud has since reverted.
    """
    if not (path := os.getenv("LED_EFFECTS_SUMMARY")):
        return
    if not changes:
        Path(path).write_text(NO_CHANGES + "\n", encoding="utf8")
        return
    lines = ["Update the LED effect list from the Oasis cloud.", ""]
    lines += [f"- {change}" for change in changes]
    if any(change.startswith(("Renamed", "Removed")) for change in changes):
        lines.append("")
        lines.append(
            "⚠️ Automations that select a renamed or removed effect by name will "
            "need updating; call this out in the release notes."
        )
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf8")


async def update_led_effects() -> None:
    """
    Fetch the LED effect records from the Grounded Labs cloud and write them,
    keyed by code and sorted by name, to
    `custom_components/oasis_mini/pyoasiscontrol/led_effects.json` if they changed.

    Raises:
        UnauthenticatedError: If the access token is missing, invalid or expired.
        aiohttp.ClientError: If the effect list can't be fetched from the cloud.
        UpdateLedEffectsError: If the cloud returns unexpected data.
    """
    if not ACCESS_TOKEN:
        raise UnauthenticatedError("GROUNDED_TOKEN is not set")

    client = OasisCloudClient(access_token=ACCESS_TOKEN)
    try:
        records = await client.async_get_led_effects()
        try:
            effects = parse_led_effects(records)
        except ValueError as ex:
            raise UpdateLedEffectsError(f"Cloud returned {ex}") from ex
    finally:
        await client.async_close()

    # Store the cloud's records unchanged, keyed by code and sorted by name like
    # tracks.json
    records = {
        str(record["code"]): record
        for record in sorted(records, key=lambda record: record["name"].lower())
    }
    current = await asyncio.to_thread(read_effects)
    if records == current:
        print(NO_CHANGES)
        await asyncio.to_thread(write_summary, [])
        return

    try:
        previous = parse_led_effects(current)
    except ValueError:
        previous = {}
    changes = describe_changes(previous, effects) or [DETAILS_ONLY]
    for change in changes:
        print(change)
    await asyncio.to_thread(write_effects, records)
    await asyncio.to_thread(write_summary, changes)


def main() -> int:
    """Run the update and return the process exit code."""
    return run_update(update_led_effects)


if __name__ == "__main__":
    sys.exit(main())
