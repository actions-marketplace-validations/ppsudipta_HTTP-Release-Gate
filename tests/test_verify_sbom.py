"""Tie a made-up OCI archive to its SBOM and commit, then break each link between them."""
import copy
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def pack(value):
    return json.dumps(value).encode()


class VerifySbom(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        labels = {"org.opencontainers.image.revision": REVISION}
        self.config = pack({"architecture": "amd64", "os": "linux", "config": {"Labels": labels}})
        self.manifest = pack({"schemaVersion": 2, "mediaType": MANIFEST, "config": {"digest": digest(self.config)}, "layers": []})
        self.index = {"schemaVersion": 2, "manifests": [{"mediaType": MANIFEST, "digest": digest(self.manifest)}]}
        # The fields that Syft 1.58.0 writes for an image.
        self.sbom = {
            "spdxVersion": "SPDX-2.3",
            "packages": [
                {
                    "SPDXID": "SPDXRef-Image",
                    "primaryPackagePurpose": "CONTAINER",
                    "checksums": [{"algorithm": "SHA256", "checksumValue": digest(self.manifest)[7:]}],
                },
                {"SPDXID": "SPDXRef-PyYAML", "name": "pyyaml"},
            ],
            "relationships": [
                {"spdxElementId": "SPDXRef-DOCUMENT", "relatedSpdxElement": "SPDXRef-Image", "relationshipType": "DESCRIBES"},
                {"spdxElementId": "SPDXRef-Image", "relatedSpdxElement": "SPDXRef-PyYAML", "relationshipType": "CONTAINS"},
            ],
        }

    def run_tool(self, *, index=None, manifest=None, config=None, sbom=None, revision=REVISION):
        """Each blob keeps the name of the original bytes, whatever is stored under it."""
        members = {
            "index.json": pack(index or self.index),
            "blobs/sha256/" + digest(self.manifest)[7:]: manifest or self.manifest,
            "blobs/sha256/" + digest(self.config)[7:]: config or self.config,
        }
        with tarfile.open(self.work / "image.tar", "w") as archive:
            for name, data in members.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        (self.work / "image.spdx.json").write_bytes(pack(sbom or self.sbom))
        return self.call(revision)

    def call(self, revision=REVISION):
        command = [sys.executable, str(ROOT / "tools/verify_sbom.py"), "image.tar", "image.spdx.json", "--revision", revision]
        return subprocess.run(command, cwd=self.work, capture_output=True, text=True, check=False)

    def test_matching_files_print_the_digest(self):
        result = self.run_tool()
        self.assertEqual((result.returncode, result.stdout.strip()), (0, digest(self.manifest)), result.stderr)

    def test_files_that_do_not_belong_together_exit_1(self):
        other = copy.deepcopy(self.sbom)
        other["packages"][0]["checksums"][0]["checksumValue"] = "b" * 64
        unlabelled = pack({"config": {"Labels": None}})
        manifest = pack({"mediaType": MANIFEST, "config": {"digest": digest(unlabelled)}})
        for name, change, said in (
            ("SBOM of another digest", {"sbom": other}, "b" * 64),
            ("another revision", {"revision": "c" * 40}, "expected " + "c" * 40),
            ("changed manifest", {"manifest": manifest}, digest(self.manifest)),
            ("changed config", {"config": unlabelled}, digest(self.config)),
        ):
            with self.subTest(name):
                result = self.run_tool(**change)
                self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
                self.assertIn(said, result.stderr)

    def test_an_image_without_the_revision_label_exits_1(self):
        self.config = pack({"config": {}})
        self.manifest = pack({"mediaType": MANIFEST, "config": {"digest": digest(self.config)}})
        self.index["manifests"][0]["digest"] = digest(self.manifest)
        self.sbom["packages"][0]["checksums"][0]["checksumValue"] = digest(self.manifest)[7:]
        result = self.run_tool()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("revision None", result.stderr)

    def test_files_that_name_no_single_image_exit_2(self):
        def sbom(change):
            value = copy.deepcopy(self.sbom)
            change(value)
            return value

        second = {"SPDXID": "SPDXRef-Other", "primaryPackagePurpose": "CONTAINER", "checksums": []}
        describes = {**self.sbom["relationships"][0], "relatedSpdxElement": "SPDXRef-Other"}
        cases = {
            "no image in the archive": {"index": {"manifests": []}},
            "two images in the archive": {"index": {"manifests": self.index["manifests"] * 2}},
            "nothing described": {"sbom": sbom(lambda value: value["relationships"].pop(0))},
            "two images described": {
                "sbom": sbom(lambda value: (value["packages"].append(second), value["relationships"].append(describes)))
            },
            "no image described": {"sbom": sbom(lambda value: value["packages"][0].pop("primaryPackagePurpose"))},
            "no digest": {"sbom": sbom(lambda value: value["packages"][0].pop("checksums"))},
            "another format": {"sbom": {"bomFormat": "CycloneDX"}},
            "short revision": {"revision": REVISION[:12]},
        }
        for name, change in cases.items():
            with self.subTest(name):
                result = self.run_tool(**change)
                self.assertEqual((result.returncode, result.stdout), (2, ""), result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_unreadable_files_exit_2(self):
        for name in ("image.tar", "image.spdx.json"):
            for data in (None, b"", b"not an archive", b"[]"):
                with self.subTest(name, data=data):
                    self.run_tool()
                    (self.work / name).unlink()
                    if data is not None:
                        (self.work / name).write_bytes(data)
                    result = self.call()
                    self.assertEqual((result.returncode, result.stdout), (2, ""), result.stderr)
                    self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
