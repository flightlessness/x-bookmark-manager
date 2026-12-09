"""Check a Sites tar archive without extracting its contents."""
import argparse
import json
import re
import tarfile
from pathlib import Path, PurePosixPath

SITE = Path(__file__).resolve().parents[1] / "sites"


def expected_files():
    journal = json.loads((SITE / "drizzle/meta/_journal.json").read_text())
    files = {"dist/server/index.js", "dist/.openai/hosting.json",
             "dist/.openai/drizzle/meta/_journal.json"}
    for entry in journal["entries"]:
        tag = entry["tag"]
        if not re.fullmatch(r"[0-9]{4}_[A-Za-z0-9_-]+", tag):
            raise ValueError(f"Invalid migration tag: {tag}")
        files.add(f"dist/.openai/drizzle/{tag}.sql")
    return files


def verify_archive(path):
    expected = expected_files()
    directories = {str(parent) for name in expected for parent in PurePosixPath(name).parents}
    seen = set()
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            if member.isdir() and member.name in directories:
                continue
            if not member.isfile() or member.name not in expected or member.name in seen:
                raise ValueError(f"Unexpected archive entry: {member.name}")
            seen.add(member.name)
    if expected - seen:
        raise ValueError(f"Missing archive entries: {sorted(expected - seen)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        verify_archive(args.archive)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"{exc}\n")
    print("Sites 发布包文件清单已通过检查")
