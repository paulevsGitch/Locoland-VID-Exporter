import json
import re
import shutil
import subprocess
from pathlib import Path


ROOT = Path.cwd()
VERSION_TAG_PATTERN = "v[0-9]*"


def run(command, *, check=True):
    """Run a command in the workspace and return its completed process."""
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    if check and result.returncode != 0:
        details = (result.stderr or result.stdout).strip()
        raise SystemExit(
            f"ERROR: command failed: {' '.join(map(str, command))}\n{details}"
        )

    return result


def archive_name(name):
    """Keep archive naming identical to build_mod.py."""
    result = re.sub(r"\s+", "_", name)
    result = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", result)
    return result.strip("._ ")


def version_key(tag):
    """Return a sortable key for ordinary numeric tags such as v0.3 or v1.2.1."""
    version = tag[1:] if tag.startswith("v") else tag
    match = re.fullmatch(r"(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?", version)
    if not match:
        # Fallback for tags with an uncommon suffix: use their numeric components.
        numbers = tuple(int(part) for part in re.findall(r"\d+", version))
        return numbers, 1, ""

    numbers = tuple(int(part) for part in match.group(1).split("."))
    prerelease = match.group(2)
    # A stable version sorts after its prerelease (v0.4 > v0.4-rc1).
    return numbers, 0 if prerelease else 1, (prerelease or "").lower()


def tag_list(*, merged=False):
    command = ["git", "tag"]
    if merged:
        command.extend(["--merged", "HEAD"])
    command.extend(["--list", VERSION_TAG_PATTERN, "--sort=-version:refname"])
    return [line.strip() for line in run(command).stdout.splitlines() if line.strip()]


def find_previous_tag(current_tag):
    """Find the highest earlier version tag that is an ancestor of HEAD."""
    all_tags = tag_list()
    reachable_tags = tag_list(merged=True)

    current_key = version_key(current_tag)
    candidates = [
        candidate
        for candidate in reachable_tags
        if candidate != current_tag and version_key(candidate) < current_key
    ]

    if candidates:
        # The version comparison is explicit, rather than relying on whichever
        # tag happens to be returned first by `git describe`.
        return max(candidates, key=version_key)

    other_tags = [candidate for candidate in all_tags if candidate != current_tag]
    if other_tags:
        tags_text = ", ".join(other_tags)
        raise SystemExit(
            "ERROR: version tags were found, but no earlier version tag is "
            "reachable from the current HEAD.\n"
            f"Found tags: {tags_text}\n"
            "Check that you are on the intended branch and that the previous "
            "release tag points to an ancestor of HEAD."
        )

    # No earlier release tags exist: this is the first versioned release.
    return None


def main():
    mod_json = ROOT / "mod.json"
    if not mod_json.is_file():
        raise SystemExit("ERROR: mod.json not found in project root folder")

    try:
        data = json.loads(mod_json.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise SystemExit(f"ERROR: Incorrect mod.json: {error}")

    if not isinstance(data, dict):
        raise SystemExit("ERROR: mod.json must be a JSON object")

    mod_name = str(data.get("name", "")).strip()
    version = str(data.get("version", "")).strip()

    if not mod_name or not version:
        raise SystemExit("ERROR: mod.json must contain name and version")

    safe_name = archive_name(mod_name)
    if not safe_name:
        raise SystemExit("ERROR: incorrect name in mod.json")

    # The build script names archives as <name>_v<version>.zip.
    archive_path = ROOT / "builds" / f"{safe_name}_v{version}.zip"
    if not archive_path.is_file():
        raise SystemExit(
            f"ERROR: packed archive not found: {archive_path}\n"
            "Run the 'Build Mod' task before creating a release."
        )

    tag = version if version.startswith("v") else f"v{version}"

    if shutil.which("git") is None:
        raise SystemExit("ERROR: Git was not found in PATH")
    if shutil.which("gh") is None:
        raise SystemExit(
            "ERROR: GitHub CLI (gh) was not found in PATH. "
            "Install it from https://cli.github.com/"
        )

    # Confirm the repository, remote and GitHub CLI authentication.
    run(["git", "rev-parse", "--show-toplevel"])
    run(["git", "remote", "get-url", "origin"])
    run(["gh", "auth", "status"])
    run(["git", "check-ref-format", f"refs/tags/{tag}"])

    # Tags on GitHub are not necessarily present in a fresh local clone.
    # Fetch them before looking for the previous release tag.
    print("Fetching release tags from origin...")
    run(["git", "fetch", "--tags", "origin"])

    head = run(["git", "rev-parse", "HEAD"]).stdout.strip()

    # If the script is retried after a partial release, reuse the tag only when
    # it already points to this exact commit.
    tag_exists = run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/tags/{tag}"],
        check=False,
    ).returncode == 0

    if tag_exists:
        tagged_commit = run(["git", "rev-parse", f"{tag}^{{}}"]).stdout.strip()
        if tagged_commit != head:
            raise SystemExit(
                f"ERROR: tag {tag} already exists and does not point to HEAD. "
                "A release tag will not be moved automatically."
            )

    previous_tag = find_previous_tag(tag)
    if previous_tag:
        log_range = f"{previous_tag}..HEAD"
        print(f"Previous release tag: {previous_tag}")
    else:
        log_range = "HEAD"
        print("No previous version tag found; this is treated as the first release.")

    # Git's default log order puts the newest commits first. --topo-order keeps
    # related commits in a consistent topological order when history has merges.
    log_result = run(
        ["git", "log", "--topo-order", "--format=%s", log_range]
    )
    commits = reversed([line.strip() for line in log_result.stdout.splitlines() if line.strip()])

    notes_lines = ["**Changes:**", ""]
    if commits:
        notes_lines.extend(f"- {message}" for message in commits)
    else:
        notes_lines.append("- No commits since the previous version tag.")
    release_notes = "\n".join(notes_lines)

    if not tag_exists:
        run(["git", "tag", "-a", tag, "-m", tag, "HEAD"])
        print(f"Created local tag: {tag}")
    else:
        print(f"Using existing local tag: {tag}")

    # Push the tag first so the GitHub release is created for that exact tag.
    run(["git", "push", "origin", f"refs/tags/{tag}"])

    run(
        [
            "gh", "release", "create", tag, str(archive_path),
            "--title", tag,
            "--notes", release_notes,
            "--verify-tag",
        ]
    )

    print(f"GitHub Release created: {tag}")
    print(f"Uploaded archive: {archive_path}")


if __name__ == "__main__":
    main()
