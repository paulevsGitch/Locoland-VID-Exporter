# SPDX-License-Identifier: MIT
"""Lightweight output-path and scene preflight for Locoland VID exports."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class PreflightResult:
    """Result of the export preflight checks."""

    ok: bool
    warnings: list[str]


def _validate_path_for_write(path: str) -> list[str]:
    """Check that the requested output path can hold a VID resource."""
    warnings: list[str] = []
    if not path or not str(path).strip():
        raise RuntimeError("Output VID is not selected. Choose a .vid file before export.")
    path = os.path.abspath(path)
    if os.path.isdir(path):
        raise RuntimeError(f"Output VID points to a directory, not a file: {path}")
    directory = os.path.dirname(path) or os.getcwd()
    if not os.path.isdir(directory):
        raise RuntimeError(f"Output directory does not exist: {directory}")
    if not os.access(directory, os.W_OK):
        raise RuntimeError(f"Output directory is not writable: {directory}")
    if os.path.exists(path) and not os.access(path, os.W_OK):
        raise RuntimeError(f"Output VID is not writable: {path}")
    root, extension = os.path.splitext(path)
    if extension.lower() != ".vid":
        warnings.append(f"Output extension is '{extension or '<none>'}', expected .vid")
    return warnings


def ensure_single_export_preflight(context, settings, path: str, *, operation: str, needs_camera: bool = True) -> PreflightResult:
    """Check the selected target, optional camera, and requested render size."""
    warnings = _validate_path_for_write(path)
    if needs_camera:
        scene = getattr(context, "scene", None)
        camera = getattr(scene, "camera", None) if scene is not None else None
        if camera is None:
            raise RuntimeError("No active camera is assigned to the scene.")
    width = int(getattr(settings, "render_width", 0))
    height = int(getattr(settings, "render_height", 0))
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Invalid VID render size: {width}x{height}")
    if width > 4096 or height > 4096:
        warnings.append(f"Large VID render size: {width}x{height}")
    return PreflightResult(True, warnings)
