#!/usr/bin/env python3
"""Build the Blender add-on ZIP using the version declared in __init__.py."""

from __future__ import annotations

import ast
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT_FILE = ROOT / "__init__.py"
BUILDS_DIR = ROOT / "builds"
ARCHIVE_BASE = "locoland_vid_exporter"

IGNORED_PATH_PARTS = {
    ".git",
    ".vscode",
    "__pycache__",
    "builds",
}
IGNORED_FILES = {
    ".editorconfig",
    ".gitignore",
    "CHANGELOG.md",
    "README.md",
    "permission.png",
    "usage.png",
}


def read_addon_version() -> str:
    """Read and validate bl_info['version'] without importing Blender modules."""
    if not INIT_FILE.is_file():
        raise FileNotFoundError(f"Add-on entry point not found: {INIT_FILE}")

    tree = ast.parse(INIT_FILE.read_text(encoding="utf-8-sig"), filename=str(INIT_FILE))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "bl_info" for target in node.targets):
            continue

        try:
            manifest = ast.literal_eval(node.value)
        except (ValueError, TypeError) as exc:
            raise ValueError("bl_info must be a literal dictionary in __init__.py") from exc

        version = manifest.get("version") if isinstance(manifest, dict) else None
        if (
            not isinstance(version, tuple)
            or len(version) != 3
            or any(not isinstance(part, int) or part < 0 for part in version)
        ):
            raise ValueError("bl_info['version'] must be a three-part non-negative integer tuple")
        return ".".join(str(part) for part in version)

    raise ValueError("Could not find bl_info assignment in __init__.py")


def should_ignore(relative_path: Path) -> bool:
    if any(part in IGNORED_PATH_PARTS for part in relative_path.parts):
        return True
    if relative_path.name in IGNORED_FILES:
        return True
    if relative_path.suffix.lower() in {".pyc", ".pyo"}:
        return True
    return False


def build_archive() -> Path:
    version = read_addon_version()
    BUILDS_DIR.mkdir(parents=True, exist_ok=True)
    archive_path = BUILDS_DIR / f"{ARCHIVE_BASE}_v{version}.zip"

    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for path in sorted(ROOT.rglob("*")):
            relative = path.relative_to(ROOT)
            if should_ignore(relative):
                continue
            archive_name = (Path(ROOT.name) / relative).as_posix()
            if path.is_dir():
                archive.write(path, archive_name.rstrip("/") + "/")
            elif path.is_file():
                archive.write(path, archive_name)

    print(f"Archive packed: {archive_path}")
    return archive_path


if __name__ == "__main__":
    build_archive()
