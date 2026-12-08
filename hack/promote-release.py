#!/usr/bin/env python3
"""Promote a release candidate to staging or from staging to production.

Usage:
  python3 hack/promote-release.py staging --candidate v1.22.5-1
  python3 hack/promote-release.py production
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ruamel.yaml import YAML

NAMESPACE = "rh-openshift-gitops-tenant"
POLL_INTERVAL = 15   # seconds between snapshot status polls
TIMEOUT = 1800       # 30 minutes total wait for snapshots
CONFIG_FILE = Path("config.yaml")

yaml = YAML()
yaml.preserve_quotes = True


def read_version() -> str:
    if not CONFIG_FILE.exists():
        print(f"[error] {CONFIG_FILE} not found in current directory.", file=sys.stderr)
        sys.exit(1)
    config = yaml.load(CONFIG_FILE.read_text())
    version = str(config.get("release", {}).get("version", "")).strip("'\"")
    if not version:
        print("[error] release.version not found in config.yaml.", file=sys.stderr)
        sys.exit(1)
    return version


def oc(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["oc", *args], check=True, text=True)


def oc_json(*args: str) -> dict:
    result = subprocess.run(["oc", *args, "-o", "json"], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def snapshot_condition(snapshot_obj: dict, cond_type: str) -> dict | None:
    for cond in snapshot_obj.get("status", {}).get("conditions", []):
        if cond.get("type") == cond_type:
            return cond
    return None


def wait_for_snapshots(snapshot_names: list[str]) -> None:
    pending = set(snapshot_names)
    deadline = time.time() + TIMEOUT

    while pending:
        if time.time() > deadline:
            print(f"[error] Timed out after {TIMEOUT}s waiting for snapshots: {pending}", file=sys.stderr)
            sys.exit(1)

        still_pending = set()
        for name in sorted(pending):
            try:
                obj = oc_json("get", "snapshot", name, "-n", NAMESPACE)
            except subprocess.CalledProcessError as e:
                print(f"  [{name}] could not fetch snapshot: {e}", file=sys.stderr)
                still_pending.add(name)
                continue

            cond = snapshot_condition(obj, "AppStudioTestSucceeded")
            if cond is None:
                print(f"  [{name}] waiting for AppStudioTestSucceeded condition...")
                still_pending.add(name)
                continue

            status = cond.get("status", "")
            reason = cond.get("reason", "")
            message = cond.get("message", "")

            if status == "True" and reason == "Passed":
                print(f"  [{name}] passed: {message}")
            elif status == "False":
                print(f"[error] [{name}] failed: {message}", file=sys.stderr)
                sys.exit(1)
            else:
                print(f"  [{name}] {reason}: {message}")
                still_pending.add(name)

        pending = still_pending
        if pending:
            time.sleep(POLL_INTERVAL)


def apply_snapshots(candidate_dir: Path) -> list[str]:
    snapshot_files = sorted(candidate_dir.glob("*-snapshot.yaml"))
    if not snapshot_files:
        print(f"[error] No *-snapshot.yaml files found in {candidate_dir}.", file=sys.stderr)
        sys.exit(1)

    names = []
    for f in snapshot_files:
        print(f"Applying snapshot: {f}")
        oc("apply", "-f", str(f))
        snap = yaml.load(f.read_text())
        name = snap.get("metadata", {}).get("name", "")
        if not name:
            print(f"[error] metadata.name not found in {f}.", file=sys.stderr)
            sys.exit(1)
        names.append(name)
        print(f"  → snapshot name: {name}")
    return names


def copy_and_apply_releases(src_dir: Path, dest_dir: Path, glob: str) -> None:
    """Copy release files matching glob from src_dir into dest_dir, then oc create each."""
    src_files = sorted(src_dir.glob(glob))
    if not src_files:
        print(f"[error] No files matching '{glob}' found in {src_dir}.", file=sys.stderr)
        sys.exit(1)

    dest_dir.mkdir(parents=True, exist_ok=True)
    for src in src_files:
        dest = dest_dir / src.name
        shutil.copy2(src, dest)
        print(f"Copied: {src} → {dest}")
        result = subprocess.run(
            ["oc", "create", "-f", str(dest)],
            check=True, capture_output=True, text=True
        )
        print(f"  → {result.stdout.strip()}")


def cmd_staging(candidate: str) -> None:
    version = read_version()
    candidate_dir = Path(f"releases/{version}/candidates/{candidate}")
    if not candidate_dir.is_dir():
        print(f"[error] Candidate directory not found: {candidate_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"==> Staging promotion: version={version} candidate={candidate}")

    snapshot_names = apply_snapshots(candidate_dir)

    print(f"\n==> Monitoring {len(snapshot_names)} snapshot(s)...")
    wait_for_snapshots(snapshot_names)

    staging_dir = Path(f"releases/{version}/staging")

    print(f"\n==> All snapshots passed. Copying release CRs to staging...")
    # Copy both stage and prod release files so production knows which candidate was staged.
    for f in sorted(candidate_dir.glob("*-release.yaml")):
        dest = staging_dir / f.name
        staging_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        print(f"Copied: {f} → {dest}")

    print(f"\n==> Applying staging release CRs...")
    stage_files = sorted(staging_dir.glob("*-stage-release.yaml"))
    if not stage_files:
        print(f"[error] No *-stage-release.yaml files found in {staging_dir}.", file=sys.stderr)
        sys.exit(1)
    for f in stage_files:
        result = subprocess.run(
            ["oc", "create", "-f", str(f)],
            check=True, capture_output=True, text=True
        )
        print(f"  → {result.stdout.strip()}")

    print("\n==> Staging promotion complete.")


def cmd_production(candidate: str) -> None:
    version = read_version()

    staging_dir = Path(f"releases/{version}/staging")
    prod_files = list(staging_dir.glob("*-prod-release.yaml")) if staging_dir.is_dir() else []
    if not prod_files:
        print(
            f"[error] No production release files found in {staging_dir}.\n"
            f"        Promote to staging first: python3 hack/promote-release.py staging --candidate <build>",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"==> Production promotion: version={version} candidate={candidate}")

    copy_and_apply_releases(
        src_dir=staging_dir,
        dest_dir=Path(f"releases/{version}/production"),
        glob="*-prod-release.yaml",
    )

    print("\n==> Production promotion complete.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Promote a release candidate to staging or production")
    sub = parser.add_subparsers(dest="target", required=True)

    stage_p = sub.add_parser("staging", help="Promote candidate to staging")
    stage_p.add_argument("--candidate", required=True, help="Candidate build tag, e.g. v1.22.5-1")

    prod_p = sub.add_parser("production", help="Promote from staging to production")
    prod_p.add_argument("--candidate", required=True, help="Candidate build tag, e.g. v1.22.5-1")

    args = parser.parse_args()

    if args.target == "staging":
        cmd_staging(args.candidate)
    else:
        cmd_production(args.candidate)


if __name__ == "__main__":
    main()
