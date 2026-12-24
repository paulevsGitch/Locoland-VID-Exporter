#!/usr/bin/env python3
"""Create a GitHub Release for the Blender add-on from its current CHANGELOG entry."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT_FILE = ROOT / "__init__.py"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"
BUILDS_DIR = ROOT / "builds"
GITHUB_REMOTE = "origin"
RELEASE_DISPLAY_NAME = "Locoland VID Exporter"
ARCHIVE_BASE = "locoland_vid_exporter"
VERSION_HEADING_RE = re.compile(
    r"^##[ \t]+\[?(?P<version>\d+\.\d+\.\d+)\]?(?:[ \t]+[—–-][ \t]+[^\r\n]*)?[ \t]*$",
    re.MULTILINE,
)


def run(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Run a command and report a readable error if it fails."""
    try:
        result = subprocess.run(
            command,
            cwd=ROOT,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required command '{command[0]}' was not found in PATH.") from exc

    if result.returncode != 0:
        details = ""
        if capture:
            details = "\n".join(
                part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
            )
        message = f"Command failed ({result.returncode}): {' '.join(command)}"
        if details:
            message += f"\n{details}"
        raise RuntimeError(message)
    return result


def read_addon_version() -> str:
    """Read bl_info['version'] without importing bpy or executing add-on code."""
    if not INIT_FILE.is_file():
        raise RuntimeError(f"Add-on entry point not found: {INIT_FILE}")

    try:
        tree = ast.parse(INIT_FILE.read_text(encoding="utf-8-sig"), filename=str(INIT_FILE))
    except (OSError, SyntaxError) as exc:
        raise RuntimeError(f"Could not parse __init__.py: {exc}") from exc

    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "bl_info" for target in node.targets):
            continue
        try:
            manifest = ast.literal_eval(node.value)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("bl_info must be a literal dictionary in __init__.py") from exc

        version = manifest.get("version") if isinstance(manifest, dict) else None
        if (
            not isinstance(version, tuple)
            or len(version) != 3
            or any(not isinstance(part, int) or part < 0 for part in version)
        ):
            raise RuntimeError("bl_info['version'] must be a three-part non-negative integer tuple")
        return ".".join(str(part) for part in version)

    raise RuntimeError("Could not find bl_info assignment in __init__.py")


def get_changelog_entry(version: str) -> str:
    """Return the Markdown body for the requested version, requiring it to be newest."""
    if not CHANGELOG_FILE.is_file():
        raise RuntimeError(f"Changelog not found: {CHANGELOG_FILE}")

    text = CHANGELOG_FILE.read_text(encoding="utf-8-sig")
    headings = list(VERSION_HEADING_RE.finditer(text))
    if not headings:
        raise RuntimeError("CHANGELOG.md has no version headings in the '## X.Y.Z' format.")

    latest_version = headings[0].group("version")
    if latest_version != version:
        raise RuntimeError(
            f"Version mismatch: __init__.py declares {version}, but the newest CHANGELOG entry is "
            f"{latest_version}. Update the changelog before releasing."
        )

    heading = headings[0]
    section_end = headings[1].start() if len(headings) > 1 else len(text)
    section = text[heading.end() : section_end].strip()
    if not section:
        raise RuntimeError(f"No release notes found under CHANGELOG version {version}.")
    return section


def ensure_git_repository() -> None:
    git_root = run(["git", "rev-parse", "--show-toplevel"], capture=True).stdout.strip()
    if Path(git_root).resolve() != ROOT.resolve():
        raise RuntimeError(
            "Run the release task from this repository. The Git root must contain __init__.py and CHANGELOG.md."
        )


def create_or_reuse_tag(tag: str, release_title: str) -> None:
    """Create and push an annotated tag, without replacing an existing tag."""
    run(["git", "fetch", "--tags", GITHUB_REMOTE])
    head = run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
    existing = subprocess.run(
        ["git", "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    if existing.returncode == 0:
        tagged_commit = existing.stdout.strip()
        if tagged_commit != head:
            raise RuntimeError(
                f"Tag {tag} already exists but points to another commit. Release stopped to avoid moving the tag."
            )
        print(f"Tag {tag} already points to the current commit.")
    else:
        run(["git", "tag", "-a", tag, "-m", release_title])
        print(f"Created annotated tag {tag}.")

    run(["git", "push", GITHUB_REMOTE, tag])


def main() -> int:
    try:
        if not shutil.which("git"):
            raise RuntimeError("Git was not found in PATH.")
        if not shutil.which("gh"):
            raise RuntimeError("GitHub CLI (gh) was not found. Install it and run 'gh auth login'.")

        ensure_git_repository()
        version = read_addon_version()
        changes = get_changelog_entry(version)

        tag = f"v{version}"
        release_title = f"{RELEASE_DISPLAY_NAME} {tag}"
        artifact = BUILDS_DIR / f"{ARCHIVE_BASE}_v{version}.zip"
        if not artifact.is_file():
            raise RuntimeError(
                f"Build archive not found: {artifact}\nRun the VS Code task 'Build' before publishing a release."
            )

        release_notes = f"## What's Changed\n\n{changes}\n"
        create_or_reuse_tag(tag, release_title)

        # A temporary UTF-8 notes file avoids shell-quoting issues for Markdown.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            suffix=".md",
            prefix="locoland-release-notes-",
            delete=False,
        ) as notes_file:
            notes_file.write(release_notes)
            notes_path = Path(notes_file.name)

        try:
            run(
                [
                    "gh",
                    "release",
                    "create",
                    tag,
                    str(artifact),
                    "--title",
                    release_title,
                    "--notes-file",
                    str(notes_path),
                    "--verify-tag",
                ]
            )
        finally:
            notes_path.unlink(missing_ok=True)

        print(f"\nPublished release: {release_title}")
        print(f"Tag: {tag}")
        print(f"Artifact: {artifact}")
        return 0
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
