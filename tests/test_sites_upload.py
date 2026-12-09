from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.sites_upload import encode, sample, send, sha


class TestUpload(TestCase):
    def test_partial_retry_delta_and_sample_preserve_cloud(self):
        class Endpoint:
            def __init__(self):
                self.hashes = {("bookmark", "old"): "before"}
                self.batches = []
                self.interrupt = False
                self.images = {}

            def manifest(self):
                return self.hashes.copy()

            def call(self, method, path, **args):
                if path.startswith("media/"):
                    if method == "PUT":
                        self.images[path] = sha(args["data"])
                    return {"digest": self.images.get(path)}
                changes = args["json"]["changes"]
                self.batches.append(changes)
                if self.interrupt:
                    self.interrupt = False
                    raise OSError("fixture network interruption")
                for change in changes:
                    key = change["kind"], change["id"]
                    if change["payload"] is None:
                        self.hashes.pop(key, None)
                    else:
                        self.hashes[key] = sha(change["payload"].encode())
                return {"saved": len(changes)}

        remote = Endpoint()
        payload = encode({"text": "样本"})
        rows = {("bookmark", str(i)): (sha(payload.encode()), payload) for i in range(89)}
        with TemporaryDirectory() as folder:
            file = Path(folder) / "fixture.jpg"
            file.write_bytes(b"example")
            files = {file.name: file}
            chosen = sample(rows)
            send(remote, chosen, files, False)
            self.assertIn(("bookmark", "old"), remote.hashes)
            remote.interrupt = True
            with self.assertRaises(OSError):
                send(remote, rows, files, True)
            send(remote, rows, files, True)
            self.assertEqual(set(rows), set(remote.hashes))
            before = len(remote.batches)
            self.assertEqual(send(remote, rows, files, True), 0)
            self.assertEqual(before, len(remote.batches))
            rows["trash", "88"] = rows.pop(("bookmark", "88"))
            self.assertEqual(send(remote, rows, files, True), 2)
            self.assertEqual({r["kind"] for r in remote.batches[-1]}, {"trash", "bookmark"})
            self.assertTrue(all(len(batch) <= 40 for batch in remote.batches))
