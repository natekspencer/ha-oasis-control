"""Helpers shared by the scripts that update bundled data from Grounded Labs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import os
from pathlib import Path
import sys
from typing import Any

from aiohttp import ClientError

# Load the bundled library directly so the integration (and Home Assistant)
# isn't imported.
sys.path.insert(0, str(Path(__file__).parent / "custom_components" / "oasis_mini"))

from pyoasiscontrol.exceptions import UnauthenticatedError

ACCESS_TOKEN = os.getenv("GROUNDED_TOKEN")


class UpdateError(Exception):
    """An update could not run, or the cloud returned unexpected data."""


def annotate(level: str, message: str) -> None:
    """Print a message, as a GitHub Actions annotation when running in a workflow."""
    if os.getenv("GITHUB_ACTIONS") == "true":
        print(f"::{level}::{message}")
    else:
        print(f"{level.upper()}: {message}")


def run_update(update: Callable[[], Coroutine[Any, Any, None]]) -> int:
    """
    Run an update, reporting expected failures as annotations.

    Returns:
        int: The process exit code: 0 on success, 1 on failure.
    """
    try:
        asyncio.run(update())
    except UnauthenticatedError as ex:
        annotate("error", f"Grounded Labs token is missing, invalid or expired: {ex}")
    except (ClientError, TimeoutError) as ex:
        annotate("error", f"Could not reach the Grounded Labs cloud: {ex!r}")
    except UpdateError as ex:
        annotate("error", str(ex))
    else:
        return 0
    return 1
