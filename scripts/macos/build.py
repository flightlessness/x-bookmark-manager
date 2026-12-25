"""Build the Apple Silicon standalone app using Homebrew Python and the project's venv."""
from pathlib import Path
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from hashlib import file_digest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from scripts.package_public import files

CHANNEL = ""
NAME = "X Bookmark Manager Dev" if CHANNEL else "X Bookmark Manager"
BUNDLE_ID = "io.github.flightlessness.bookmarks" + (".dev" if CHANNEL else "")
VERSION = "0.2.1"
BUILD = "6"
MIN_OS = "26.0"
TAG = f"X-Bookmark-Manager-{VERSION}{CHANNEL}-mac-arm64"
PY = f"python{sys.version_info.major}.{sys.version_info.minor}"
PACKAGES = "blinker certifi charset_normalizer click dotenv flask greenlet idna itsdangerous jinja2 markupsafe playwright requests urllib3 werkzeug".split()


def call(*args):
    subprocess.run(list(map(str, args)), check=True)


def copy_tree(src, dst, skip=()):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", "*.pyo", ".DS_Store", ".git", ".env", "*.db", *skip))


def runtime(dest):
    base = Path(sys.base_prefix)
    lib = dest / "lib"
    std = lib / PY
    (dest / "bin").mkdir(parents=True)
    copy_tree(base / "lib" / PY, std, ("site-packages", "test", "tests", "idlelib",
             "ensurepip", "turtledemo", "tkinter", "config-*", "*.a"))
    packages = Path(sys.prefix) / "lib" / PY / "site-packages"
    for name in PACKAGES:
        copy_tree(packages / name, std / "site-packages" / name, ("tests",))
        distribution = "python_dotenv" if name == "dotenv" else name
        info, = packages.glob(distribution + "-*.dist-info")
        copy_tree(info, std / "site-packages" / info.name, ("direct_url.json", "RECORD"))
    python = dest / "bin/python3"
    # Homebrew bin/python is a framework stub that re-execs Python.app.
    shutil.copy2(base / "Resources/Python.app/Contents/MacOS/Python", python)
    core = lib / "Python"
    shutil.copy2(base / "Python", core)
    notices = dest / "notices"
    notices.mkdir()
    for name in ("openssl@4", "xz", "zstd", "mpdecimal", "sqlite", "python@3.15"):
        for file in (Path("/opt/homebrew/opt") / name).glob("*"):
            if file.is_file() and file.name.startswith(("LICENSE", "COPYING", "COPYRIGHT")):
                shutil.copy2(file, notices / (name + "-" + file.name))
    # Relocate transitive non-system dylibs so the app never needs Homebrew.
    queue = [python, core, *std.rglob("*.so"), *std.rglob("*.dylib"),
             std / "site-packages/playwright/driver/node"]
    for binary in queue:
        binary.chmod(0o755)
        flags = []
        lines = subprocess.check_output(["otool", "-arch", "arm64", "-L", str(binary)], text=True).splitlines()
        for line in lines[1:]:
            if not line.startswith("\t"):
                continue
            dep = line.strip().split(" (")[0]
            if dep.startswith(("/usr/lib/", "/System/Library/")):
                continue
            if not dep.startswith("/opt/homebrew/"):
                raise RuntimeError(f"Check external dependency {dep} in {binary.name}")
            target = lib / Path(dep).name
            if target == binary:
                flags.extend(["-id", "@loader_path/" + target.name])
                continue
            if not target.exists():
                shutil.copy2(dep, target)
                queue.append(target)
            flags.extend(["-change", dep, "@loader_path/" + os.path.relpath(target, binary.parent)])
        if flags:
            call("install_name_tool", *flags, binary)
        call("codesign", "--force", "--sign", "-", "--timestamp=none", binary)
    return queue


def audit_runtime(exe, runtime_files):
    """Verify the actual arm64 deployment targets and relocated libraries."""
    binaries = [exe, *runtime_files]
    targets = subprocess.check_output(
        ["otool", "-arch", "arm64", "-l", *binaries], text=True
    )
    versions = re.findall(r"^\s*minos\s+([\d.]+)$", targets, re.M)
    if len(versions) != len(binaries):
        raise RuntimeError("Missing arm64 deployment target in packaged files")
    target_os = tuple(map(int, MIN_OS.split("."))) + (0,)
    for binary, version in zip(binaries, versions):
        if tuple(map(int, version.split("."))) > target_os:
            raise RuntimeError(f"{binary.name} requires macOS {version}, expected {MIN_OS} or earlier")
    dependencies = subprocess.check_output(
        ["otool", "-arch", "arm64", "-L", *binaries], text=True
    )
    packaged = {path.resolve() for path in binaries}
    binary = None
    for line in dependencies.splitlines():
        if line.endswith(":"):
            binary = Path(line[:-1].split(" (architecture ")[0])
        elif line.startswith("\t"):
            dep = line.strip().split(" (")[0]
            if dep.startswith(("/usr/lib/", "/System/Library/")):
                continue
            if dep.startswith("@loader_path/") and binary is not None:
                target = binary.parent / dep.removeprefix("@loader_path/")
                if target.resolve(strict=True) in packaged:
                    continue
            raise RuntimeError(f"Unbundled dependency {dep} in {binary}")
    print(f"Verified {len(binaries)} arm64 binaries for macOS {MIN_OS}", flush=True)


def build(work):
    image = work / "image"
    app = image / (NAME + ".app")
    contents = app / "Contents"
    res = contents / "Resources"
    exe = contents / "MacOS/BookmarkManager"
    exe.parent.mkdir(parents=True)
    call("swiftc", "-target", f"arm64-apple-macosx{MIN_OS}", "-swift-version", "5", "-module-cache-path", os.environ.get("SWIFT_MODULECACHE_PATH", work / "modules"),
         HERE / "main.swift", HERE / "LibraryWindow.swift", "-o", exe)
    icons = work / "Bookmark.iconset"
    icons.mkdir()
    res.mkdir()
    call("swiftc", "-module-cache-path", os.environ.get("SWIFT_MODULECACHE_PATH", work / "modules"),
         HERE / "icon.swift", "-o", work / "icon")
    call(work / "icon", icons)
    # ICNS uses big-endian length-prefixed PNG representations.
    def chunk(key, data):
        return key.encode("ascii") + (len(data) + 8).to_bytes(4, "big") + data
    chunks = []
    for size, normal, retina in [(16,"icp4","ic11"),(32,"icp5","ic12"),(128,"ic07","ic13"),
                                  (256,"ic08","ic14"),(512,"ic09","ic10")]:
        for suffix, key in [("", normal), ("@2x", retina)]:
            chunks.append(chunk(key, (icons / f"icon_{size}x{size}{suffix}.png").read_bytes()))
    (res / "Bookmark.icns").write_bytes(chunk("icns", b"".join(chunks)))
    info = dict(CFBundleExecutable=exe.name, CFBundleIconFile="Bookmark", CFBundleIdentifier=BUNDLE_ID,
                CFBundleName=NAME, CFBundleDisplayName=NAME, CFBundleVersion=BUILD,
                CFBundleShortVersionString=VERSION, CFBundlePackageType="APPL",
                LSMinimumSystemVersion=MIN_OS, NSHighResolutionCapable=True,
                CFBundleDevelopmentRegion="en", CFBundleLocalizations=["en", "zh-Hans"])
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    src = res / "manager"
    for name, content in files(ROOT).items():
        dest = src / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content.encode("utf-8"))
    shutil.copy2(HERE / "desktop.py", src / "desktop.py")
    shutil.copyfile(HERE / "Read Me.txt", res / "Read Me.txt")
    audit_runtime(exe, runtime(res / "runtime"))
    for file in res.rglob("*"):
        if (file.is_symlink() or file.name in {".env", "tokens.json", "tokens.lists.json", "sites_upload.py",
                                              "sites", "bookmark_media", ".runtime", "Reports", "Chrome"}
                or file.name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".log"))
                or file.name.startswith("bookmark_diagnostic_")):
            raise RuntimeError(f"Unexpected file: {file.name}")
    call("codesign", "--force", "--sign", "-", "--timestamp=none", app)
    call("codesign", "--verify", "--strict", "--deep", app)
    (image / "Applications").symlink_to("/Applications")
    shutil.copy2(HERE / "Read Me.txt", image / "Read Me.txt")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    def save(path):
        with path.open("rb") as fh:
            digest = file_digest(fh, "sha256").hexdigest()
        shutil.copy2(path, out / path.name)
        (out / (path.name + ".sha256")).write_text(f"{digest}  {path.name}\n")
        print(out / path.name, flush=True)

    archive = work / (TAG + ".zip")
    call("ditto", "--norsrc", "-c", "-k", "--keepParent", app, archive)
    # Launch the extracted app through Swift with no developer tools on PATH.
    extracted = work / "测试 Install"
    call("ditto", "-x", "-k", archive, extracted)
    installed = extracted / app.name
    call("codesign", "--verify", "--strict", "--deep", installed)
    home = work / "test-home"
    home.mkdir()
    subprocess.run([installed / exe.relative_to(app), "--verify-bundle"],
                   check=True, cwd=home, timeout=90,
                   env={"HOME":str(home),"PATH":"/usr/bin:/bin","LANG":"en_US.UTF-8","TMPDIR":str(work)})
    call("codesign", "--verify", "--strict", "--deep", installed)
    dmg = work / (TAG + ".dmg")
    # Build an HFS+ filesystem without attaching a writable virtual disk.
    hybrid = work / "bookmarks.dmg"
    call("hdiutil", "makehybrid", "-hfs", "-hfs-volume-name", NAME, "-o", hybrid, image)
    if not hybrid.exists():
        hybrid, = work.glob("bookmarks.dmg.*")
    call("hdiutil", "convert", hybrid, "-format", "UDZO", "-o", dmg)
    call("hdiutil", "verify", dmg)
    save(archive)
    save(dmg)


if __name__ == "__main__":
    if sys.platform != "darwin" or platform.machine() != "arm64" or sys.prefix == sys.base_prefix:
        sys.exit("Use the project virtual environment on an Apple Silicon Mac.")
    with tempfile.TemporaryDirectory(prefix="xbm-app-") as folder:
        build(Path(folder).resolve())
