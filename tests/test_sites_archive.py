import io
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.check_sites_archive import SITE, verify_archive


class SitesArchiveTests(TestCase):
    def test_built_worker_and_migrations(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "release.tar"
            with tarfile.open(path, "w") as archive:
                archive.add(SITE / "dist", arcname="dist")
                archive.add(SITE / "drizzle", arcname="dist/.openai/drizzle")
            verify_archive(path)

    def test_reject_private_files_and_links(self):
        for name in ("dist/.env.sites", "dist/.openai/bookmarks.db", "dist/server/index.js"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                path = Path(directory) / "bad.tar"
                with tarfile.open(path, "w") as archive:
                    entry = tarfile.TarInfo(name)
                    if name.endswith(".js"):
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = "../../.env.sites"
                    archive.addfile(entry, io.BytesIO())
                with self.assertRaisesRegex(ValueError, "Unexpected archive entry"):
                    verify_archive(path)
