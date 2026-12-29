# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Keep the paths in a job request inside the service's directories."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel


def _path_fields(model: BaseModel, prefix: str = "") -> Iterator[tuple[str, str]]:
    """Yield the dotted name and value of every ``*_path`` field that is set."""
    for name, value in model:
        if isinstance(value, BaseModel):
            yield from _path_fields(value, f"{prefix}{name}.")
        elif name.endswith("_path") and value:
            yield f"{prefix}{name}", str(value)


def path_errors(
    scenario: BaseModel | None, data_dir: Path | None, run_dir_name: str | None = None
) -> list[str]:
    """Return one line per path that leaves its directory; no *data_dir* means no limit."""
    errors = []
    if scenario is not None and data_dir is not None:
        root = data_dir.resolve()
        for field, value in _path_fields(scenario):
            try:
                inside = (root / value).resolve().is_relative_to(root)
            except (OSError, ValueError, RuntimeError):  # not a usable path
                inside = False
            if not inside:
                errors.append(f"{field}: must be a file inside the service's data directory")
    if run_dir_name and not re.fullmatch(r"\w[\w .-]*", run_dir_name):
        errors.append("run_dir_name: must be a plain folder name")
    return errors
