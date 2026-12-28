# SPDX-License-Identifier: MIT
"""One temporary working directory per VID export operation."""
from __future__ import annotations

import os
import shutil
import tempfile


def create_export_temp_dir(output_path: str) -> str:
    """Create the export's single temporary directory beside its output VID."""
    raw_path = str(output_path or "").strip()
    if not raw_path:
        raise ValueError("An output VID path is required for temporary render data")
    target = os.path.abspath(os.path.expanduser(raw_path))
    output_dir = os.path.dirname(target) or os.getcwd()
    os.makedirs(output_dir, exist_ok=True)
    return tempfile.mkdtemp(prefix=".locoland_vid_", dir=output_dir)


def cleanup_export_temp_dir(path: str | None) -> None:
    """Remove the complete per-export working directory, including failed frames."""
    if not path:
        return
    target = os.path.abspath(str(path))
    shutil.rmtree(target, ignore_errors=False)


def safe_cleanup_export_temp_dir(path: str | None, *, operation: str = "Export temp cleanup") -> None:
    """Best-effort cleanup that logs failures instead of silently hiding them."""
    if not path:
        return
    try:
        cleanup_export_temp_dir(path)
    except FileNotFoundError:
        return
    except Exception as exc:
        from ..diagnostics import log_script_exception
        log_script_exception(operation, exc)
