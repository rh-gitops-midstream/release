#!/usr/bin/env python3
"""Verify that bundle CSV relatedImages match snapshot component images.

Usage:
  python3 hack/verify-bundle-images.py \
    --snapshot-file releases/<ver>/candidates/<build>/bundle-snapshot.yaml \
    [--auth-file ~/.config/containers/auth.json]

Extracts the bundle image from the snapshot, reads the CSV inside it, then
checks that every non-bundle snapshot component has its sha256 digest
referenced in the CSV relatedImages list.

External images (not in the snapshot) are listed but not failed on.
Exit code 0 = all snapshot components found; 1 = any missing.
"""

import argparse
import json
import sys
import tarfile
import tempfile
from pathlib import Path

from ruamel.yaml import YAML
import subprocess

yaml = YAML()
yaml.preserve_quotes = True


# ---------------------------------------------------------------------------
# Skopeo helpers
# ---------------------------------------------------------------------------

def _skopeo(*args: str) -> None:
    result = subprocess.run(["skopeo", *args], check=True, capture_output=True, text=True)
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)


def copy_to_oci(image: str, dest: Path, auth_file: str = "") -> None:
    args = [
        "copy",
        "--override-os", "linux",
        "--override-arch", "amd64",
    ]
    if auth_file:
        args += ["--authfile", auth_file]
    args += [f"docker://{image}", f"oci:{dest}"]
    _skopeo(*args)


# ---------------------------------------------------------------------------
# OCI image extraction
# ---------------------------------------------------------------------------

def _read_blob(blobs_dir: Path, digest: str) -> dict:
    algo, hex_val = digest.split(":", 1)
    return json.loads((blobs_dir / algo / hex_val).read_bytes())


def _resolve_manifest(oci_dir: Path) -> dict:
    """Walk the OCI index to find the linux/amd64 image manifest."""
    blobs = oci_dir / "blobs"
    index = json.loads((oci_dir / "index.json").read_bytes())

    def pick_manifest(descriptors: list) -> dict | None:
        for desc in descriptors:
            media_type = desc.get("mediaType", "")
            if "image.manifest" in media_type:
                return _read_blob(blobs, desc["digest"])
            if "image.index" in media_type or not media_type:
                nested = _read_blob(blobs, desc["digest"])
                # prefer linux/amd64
                for m in nested.get("manifests", []):
                    plat = m.get("platform", {})
                    if plat.get("os") == "linux" and plat.get("architecture") == "amd64":
                        return _read_blob(blobs, m["digest"])
                # fallback: first nested manifest
                if nested.get("manifests"):
                    return _read_blob(blobs, nested["manifests"][0]["digest"])
        return None

    manifest = pick_manifest(index.get("manifests", []))
    if manifest is None:
        raise RuntimeError("Could not resolve an image manifest from the OCI index")
    return manifest


def extract_csv(oci_dir: Path) -> dict | None:
    """Return the parsed ClusterServiceVersion from the bundle image layers."""
    blobs = oci_dir / "blobs"
    manifest = _resolve_manifest(oci_dir)

    for layer_desc in manifest.get("layers", []):
        algo, hex_val = layer_desc["digest"].split(":", 1)
        layer_path = blobs / algo / hex_val
        try:
            with tarfile.open(layer_path, "r:*") as tf:
                for member in tf.getmembers():
                    name = member.name.lstrip("./")
                    if not (name.startswith("manifests/") and name.endswith(".yaml")):
                        continue
                    fobj = tf.extractfile(member)
                    if fobj is None:
                        continue
                    content = yaml.load(fobj.read().decode("utf-8"))
                    if isinstance(content, dict) and content.get("kind") == "ClusterServiceVersion":
                        return content
        except (tarfile.TarError, OSError):
            continue
    return None


# ---------------------------------------------------------------------------
# Digest helpers
# ---------------------------------------------------------------------------

def parse_digest(image_ref: str) -> str:
    """Return 'sha256:<hex>' from an image reference containing '@sha256:<hex>'."""
    if "@sha256:" in image_ref:
        return "sha256:" + image_ref.split("@sha256:", 1)[1]
    return ""


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify bundle CSV relatedImages match snapshot components"
    )
    parser.add_argument("--snapshot-file", required=True,
                        help="Path to bundle-snapshot.yaml")
    parser.add_argument("--auth-file", default="",
                        help="Container registry auth file (skopeo/podman format)")
    args = parser.parse_args()

    snap_path = Path(args.snapshot_file)
    if not snap_path.exists():
        print(f"[error] Snapshot file not found: {snap_path}", file=sys.stderr)
        sys.exit(1)

    snap = yaml.load(snap_path.read_text())
    components = (snap.get("spec") or {}).get("components") or []

    # Partition components: bundle vs others
    bundle_image: str | None = None
    snapshot_components: dict[str, str] = {}  # digest -> component name

    for comp in components:
        name = comp.get("name", "")
        image = comp.get("containerImage", "")
        digest = parse_digest(image)
        if "bundle" in name:
            bundle_image = image
        elif digest:
            snapshot_components[digest] = name

    if not bundle_image:
        print("[error] No bundle component found in snapshot", file=sys.stderr)
        sys.exit(1)

    print(f"Bundle image: {bundle_image}")
    print(f"\nSnapshot non-bundle components ({len(snapshot_components)}):")
    for digest, name in sorted(snapshot_components.items(), key=lambda x: x[1]):
        print(f"  {name}  ({digest[:29]}...)")

    # Pull bundle image and extract CSV
    with tempfile.TemporaryDirectory() as tmp:
        oci_dir = Path(tmp) / "oci"
        print(f"\nCopying bundle image to local OCI layout...")
        copy_to_oci(bundle_image, oci_dir, args.auth_file)

        print("Extracting ClusterServiceVersion from bundle layers...")
        csv = extract_csv(oci_dir)

    if csv is None:
        print("[error] No ClusterServiceVersion found in bundle manifests", file=sys.stderr)
        sys.exit(1)

    csv_name = (csv.get("metadata") or {}).get("name", "<unknown>")
    print(f"CSV: {csv_name}")

    # Collect all digests referenced by the CSV relatedImages
    related_images = (csv.get("spec") or {}).get("relatedImages") or []
    csv_digests: set[str] = set()
    for ri in related_images:
        d = parse_digest(ri.get("image", ""))
        if d:
            csv_digests.add(d)

    print(f"\nCSV relatedImages: {len(related_images)} entries, {len(csv_digests)} unique digests")

    # Verify each snapshot component digest is present in the CSV
    print("\nVerifying snapshot components against CSV relatedImages:")
    missing: list[str] = []
    for digest, name in sorted(snapshot_components.items(), key=lambda x: x[1]):
        if digest in csv_digests:
            print(f"  [ok]   {name}")
        else:
            print(f"  [FAIL] {name}  (digest {digest[:29]}... not in CSV)")
            missing.append(name)

    # List CSV images not in snapshot (external images like redis, haproxy)
    snapshot_digest_set = set(snapshot_components.keys())
    external = [
        ri for ri in related_images
        if parse_digest(ri.get("image", "")) and
           parse_digest(ri.get("image", "")) not in snapshot_digest_set
    ]
    if external:
        print(f"\nExternal images in CSV (not in snapshot — skipped):")
        for ri in external:
            print(f"  {ri.get('name', '?')}: {ri.get('image', '?')}")

    if missing:
        print(
            f"\n[error] {len(missing)} snapshot component(s) not referenced in CSV relatedImages:",
            file=sys.stderr,
        )
        for m in missing:
            print(f"  - {m}", file=sys.stderr)
        sys.exit(1)

    print(f"\nAll {len(snapshot_components)} snapshot components verified in CSV relatedImages.")


if __name__ == "__main__":
    main()
