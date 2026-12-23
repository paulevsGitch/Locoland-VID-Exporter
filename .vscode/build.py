import json
import re
import zipfile
from pathlib import Path

archive_base = "locoland_vid_exporter"
version = "1.0.0"

ignore = {
	".vscode",
	".editorconfig",
	"builds",
	"README.md",
	"permission.png",
	".gitignore",
	"usage.png",
	".git"
}

root = Path.cwd()
builds_dir = root / "builds"
builds_dir.mkdir(parents=True, exist_ok=True)

archive_path = builds_dir / f"{archive_base}_v{version}.zip"

with zipfile.ZipFile(
	archive_path,
	"w",
	compression=zipfile.ZIP_DEFLATED,
) as archive:
	for path in root.rglob("*"):
		relative = path.relative_to(root)

		if relative.parts[0] in ignore:
			continue

		archive_name = (Path(root.name) / relative).as_posix()

		if path.is_dir():
			archive.write(path, archive_name.rstrip("/") + "/")
		elif path.is_file():
			archive.write(path, archive_name)

print(f"Archive packed: {archive_path}")