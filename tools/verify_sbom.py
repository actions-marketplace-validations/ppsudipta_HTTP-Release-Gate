"""Check offline that an SPDX SBOM describes one OCI image archive and that the image comes from one commit.

    python3 tools/verify_sbom.py image.tar image.spdx.json --revision COMMIT

Exit 0: the archive, the SBOM and the commit belong together. Exit 1: they do not. Exit 2: a file cannot be used.
"""
import argparse
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

MANIFEST = "application/vnd.oci.image.manifest.v1+json"
REVISION = "org.opencontainers.image.revision"
MAX_JSON = 32 << 20


class Mismatch(Exception):
    """The files can be read and do not belong together."""


def read(archive, name):
    member = archive.getmember(name)
    if not member.isfile() or member.size > MAX_JSON:
        raise ValueError(f"{name} is not a file of at most {MAX_JSON} bytes")
    return archive.extractfile(member).read()


def blob(archive, descriptor):
    """The JSON that a descriptor points to, once its bytes have the digest that the descriptor gives."""
    digest = descriptor["digest"]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("a digest in the archive is not SHA-256")
    data = read(archive, "blobs/sha256/" + digest[7:])
    if hashlib.sha256(data).hexdigest() != digest[7:]:
        raise Mismatch(f"the archive holds other bytes under {digest}")
    return json.loads(data)


def image(path):
    """The manifest digest and the revision label of the only image in an OCI archive."""
    with tarfile.open(path, "r:") as archive:
        manifests = json.loads(read(archive, "index.json"))["manifests"]
        if len(manifests) != 1 or manifests[0]["mediaType"] != MANIFEST:
            raise ValueError("the archive must hold exactly one image for one platform")
        config = blob(archive, blob(archive, manifests[0])["config"])
        return manifests[0]["digest"], (config["config"].get("Labels") or {}).get(REVISION)


def described(path):
    """The digest of the only image that an SPDX 2.3 document describes."""
    document = json.loads(Path(path).read_bytes())
    if document["spdxVersion"] != "SPDX-2.3":
        raise ValueError("the SBOM must be SPDX 2.3 JSON")
    roots = {link["relatedSpdxElement"] for link in document["relationships"]
             if link["relationshipType"] == "DESCRIBES" and link["spdxElementId"] == "SPDXRef-DOCUMENT"}
    found = [item for item in document["packages"] if item["SPDXID"] in roots]
    if len(roots) != 1 or len(found) != 1 or found[0].get("primaryPackagePurpose") != "CONTAINER":
        raise ValueError("the SBOM must describe exactly one container image")
    sums = [item["checksumValue"] for item in found[0].get("checksums", []) if item["algorithm"] == "SHA256"]
    if len(sums) != 1:
        raise ValueError("the image in the SBOM must have exactly one SHA-256")
    return "sha256:" + sums[0]


def verify(archive, sbom, revision):
    digest, label = image(archive)
    listed = described(sbom)
    if listed != digest:
        raise Mismatch(f"the SBOM describes {listed}, the archive holds {digest}")
    if label != revision:
        raise Mismatch(f"the image is labelled with revision {label}, expected {revision}")
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check that an SBOM, an OCI image archive and a commit belong together.")
    parser.add_argument("archive", help="OCI archive of one image")
    parser.add_argument("sbom", help="SPDX 2.3 JSON of that image")
    parser.add_argument("--revision", required=True, help="full commit SHA in the image's revision label")
    options = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", options.revision):
        parser.error("--revision must be a full commit SHA")
    try:
        print(verify(options.archive, options.sbom, options.revision))
    except Mismatch as error:
        print(f"SBOM mismatch: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"Cannot verify: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
