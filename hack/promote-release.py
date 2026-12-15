#!/usr/bin/env python3
"""Promote a release candidate to staging or from staging to production.

Usage:
  python3 hack/promote-release.py staging --candidate v1.22.5-1
  python3 hack/promote-release.py production
"""

import argparse
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ruamel.yaml import YAML, CommentedMap, CommentedSeq

# Import fetch-jira-cves from the same directory (hyphens in filename require importlib)
_cve_spec = importlib.util.spec_from_file_location(
    "fetch_jira_cves", Path(__file__).parent / "fetch-jira-cves.py"
)
_cve_mod = importlib.util.module_from_spec(_cve_spec)
_cve_spec.loader.exec_module(_cve_mod)
fetch_cves = _cve_mod.fetch_cves
EmbargoCVEFound = _cve_mod.EmbargoCVEFound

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


SNAPSHOT_RESOURCE = "snapshots.appstudio.redhat.com"

COMPONENT_SNAPSHOTS = {
    "containers": "bundle-snapshot.yaml",
    "cli":        "cli-snapshot.yaml",
    "chart":      "chart-snapshot.yaml",
}


def kubectl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["kubectl", *args], check=True, text=True)


def kubectl_json(*args: str) -> dict:
    result = subprocess.run(["kubectl", *args, "-o", "json"], check=True, capture_output=True, text=True)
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
                obj = kubectl_json("get", SNAPSHOT_RESOURCE, name, "-n", NAMESPACE)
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


def apply_snapshots(candidate_dir: Path, components: set) -> list[str]:
    snapshot_files = []
    for component in ("containers", "cli", "chart"):  # deterministic order
        if component not in components:
            continue
        filename = COMPONENT_SNAPSHOTS[component]
        path = candidate_dir / filename
        if not path.exists():
            print(f"[warn] {filename} not found in {candidate_dir}, skipping.", file=sys.stderr)
            continue
        snapshot_files.append(path)

    if not snapshot_files:
        print(f"[error] No snapshot files found for components {sorted(components)} in {candidate_dir}.",
              file=sys.stderr)
        sys.exit(1)

    names = []
    for f in snapshot_files:
        print(f"Applying snapshot: {f}", flush=True)
        kubectl("apply", "-f", str(f))
        snap = yaml.load(f.read_text())
        name = snap.get("metadata", {}).get("name", "")
        if not name:
            print(f"[error] metadata.name not found in {f}.", file=sys.stderr)
            sys.exit(1)
        names.append(name)
        print(f"  → snapshot name: {name}", flush=True)
    return names




def determine_advisory_type(version: str, explicit: str = "") -> str:
    """Return RHEA (x.y.0) or RHBA (x.y.z, z>0); RHSA must be passed explicitly."""
    if explicit:
        return explicit
    parts = version.split(".")
    z = int(parts[2]) if len(parts) >= 3 else 0
    return "RHEA" if z == 0 else "RHBA"


def write_release_yaml(dest: Path, generate_name: str, release_plan: str,
                       snapshot_name: str, advisory_type: str,
                       cves: list | None = None) -> None:
    """Write a Release CR YAML file."""
    release = CommentedMap()
    release["apiVersion"] = "appstudio.redhat.com/v1alpha1"
    release["kind"] = "Release"
    meta = CommentedMap()
    meta["generateName"] = generate_name
    meta["namespace"] = NAMESPACE
    release["metadata"] = meta
    spec = CommentedMap()
    release_notes = CommentedMap()
    release_notes["type"] = advisory_type
    if cves:
        cve_seq = CommentedSeq()
        for entry in cves:
            m = CommentedMap()
            m["key"] = entry["key"]
            m["component"] = entry["component"]
            cve_seq.append(m)
        release_notes["cves"] = cve_seq
    data = CommentedMap()
    data["releaseNotes"] = release_notes
    spec["data"] = data
    spec["gracePeriodDays"] = 30
    spec["releasePlan"] = release_plan
    spec["snapshot"] = snapshot_name
    release["spec"] = spec
    dest.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    yaml.dump(release, buf)
    dest.write_text(buf.getvalue())
    print(f"Written: {dest}")


def generate_release_yamls(dest_dir: Path, candidate_dir: Path, version: str,
                           build: str, application: str, advisory_type: str,
                           components: set | None = None,
                           cves: list | None = None) -> None:
    """Generate stage and prod Release CRs from snapshot files in the candidate dir."""
    if components is None:
        components = {"containers"}
    build_id = build.lstrip("v").rsplit("-", 1)[-1]  # "3" from "v1.23.0-3"
    ver_slug = version.replace(".", "-")              # "1-20-14" from "1.20.14"
    dest_dir.mkdir(parents=True, exist_ok=True)

    if "containers" in components:
        bundle_snap = candidate_dir / "bundle-snapshot.yaml"
        if bundle_snap.exists():
            snap_name = yaml.load(bundle_snap.read_text())["metadata"]["name"]
            write_release_yaml(
                dest=dest_dir / "bundle-stage-release.yaml",
                generate_name=f"gitops-{ver_slug}-{build_id}-stage-",
                release_plan=f"{application}-stage",
                snapshot_name=snap_name,
                advisory_type=advisory_type,
                cves=cves,
            )

    if "cli" in components:
        cli_snap = candidate_dir / "cli-snapshot.yaml"
        if cli_snap.exists():
            snap_name = yaml.load(cli_snap.read_text())["metadata"]["name"]
            write_release_yaml(
                dest=dest_dir / "cli-stage-release.yaml",
                generate_name=f"gitops-{ver_slug}-{build_id}-cli-stage-",
                release_plan=f"{application}-cli-stage",
                snapshot_name=snap_name,
                advisory_type=advisory_type,
            )

    if "chart" in components:
        chart_snap = candidate_dir / "chart-snapshot.yaml"
        if chart_snap.exists():
            snap_name = yaml.load(chart_snap.read_text())["metadata"]["name"]
            write_release_yaml(
                dest=dest_dir / "chart-stage-release.yaml",
                generate_name=f"gitops-{ver_slug}-{build_id}-chart-stage-",
                release_plan=f"{application}-chart-stage",
                snapshot_name=snap_name,
                advisory_type=advisory_type,
            )


def read_application() -> str:
    config = yaml.load(Path("config.yaml").read_text())
    application = str(
        config.get("release", {}).get("konflux", {}).get("application", "")
    ).strip("'\"")
    if not application:
        print("[error] release.konflux.application not found in config.yaml.", file=sys.stderr)
        sys.exit(1)
    return application


def cmd_staging(candidate: str, advisory_type: str = "",
                components: set | None = None) -> None:
    version = read_version()
    application = read_application()
    candidate_dir = Path(f"releases/{version}/candidates/{candidate}")
    if not candidate_dir.is_dir():
        print(f"[error] Candidate directory not found: {candidate_dir}", file=sys.stderr)
        sys.exit(1)

    if not components:
        components = {"containers"}
    advisory = determine_advisory_type(version, explicit=advisory_type)

    # Fetch CVEs from Jira for the bundle release (containers component)
    cves: list | None = None
    if "containers" in components:
        major, minor = version.split(".")[:2]
        ver_slug = f"{major}-{minor}"
        try:
            cves = fetch_cves(version, ver_slug, tekton_dir=Path(".tekton"))
        except EmbargoCVEFound:
            print("[error] Halting staging promotion: embargoed CVEs must be handled before promoting.",
                  file=sys.stderr)
            sys.exit(1)
        # Auto-upgrade advisory to RHSA when CVEs are present and no explicit type was given
        if cves and not advisory_type:
            advisory = "RHSA"
            print(f"==> Advisory type upgraded to RHSA (CVEs found).")

    print(f"==> Staging promotion: version={version} candidate={candidate} "
          f"advisory={advisory} components={sorted(components)}")

    snapshot_names = apply_snapshots(candidate_dir, components)

    print(f"\n==> Monitoring {len(snapshot_names)} snapshot(s)...", flush=True)
    wait_for_snapshots(snapshot_names)

    staging_dir = Path(f"releases/{version}/staging")

    print(f"\n==> All snapshots passed. Generating release CRs in staging...", flush=True)
    generate_release_yamls(staging_dir, candidate_dir, version, candidate, application, advisory, components, cves)

    print(f"\n==> Copying snapshots, config.yaml, and CHANGELOG.md to staging...")
    staging_dir.mkdir(parents=True, exist_ok=True)
    for component in ("containers", "cli", "chart"):
        if component not in components:
            continue
        src = candidate_dir / COMPONENT_SNAPSHOTS[component]
        if src.exists():
            shutil.copy2(src, staging_dir / src.name)
            print(f"Copied: {src} → {staging_dir / src.name}")
    for name in ("config.yaml", "CHANGELOG.md"):
        src = candidate_dir / name
        if src.exists():
            shutil.copy2(src, staging_dir / name)
            print(f"Copied: {src} → {staging_dir / name}")

    print("\n==> Staging promotion complete. Open a PR with the staging/ files; they will be applied to the cluster on merge.")


def cmd_production(candidate: str) -> None:
    version = read_version()
    staging_dir = Path(f"releases/{version}/staging")
    prod_dir = Path(f"releases/{version}/production")

    stage_files = sorted(staging_dir.glob("*-stage-release.yaml")) if staging_dir.is_dir() else []
    if not stage_files:
        print(
            f"[error] No staging release files found in {staging_dir}.\n"
            f"        Promote to staging first: python3 hack/promote-release.py staging --candidate <build>",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"==> Production promotion: version={version} candidate={candidate}")

    for stage_file in stage_files:
        d = yaml.load(stage_file.read_text())
        prod_name = stage_file.name.replace("-stage-release.yaml", "-prod-release.yaml")
        # Carry over CVEs from staging YAML (may be absent in older files)
        raw_cves = d.get("spec", {}).get("data", {}).get("releaseNotes", {}).get("cves")
        cves = [{"key": c["key"], "component": c["component"]} for c in raw_cves] if raw_cves else None
        write_release_yaml(
            dest=prod_dir / prod_name,
            generate_name=d["metadata"]["generateName"].removesuffix("-stage-") + "-prod-",
            release_plan=d["spec"]["releasePlan"].removesuffix("-stage") + "-prod",
            snapshot_name=d["spec"]["snapshot"],
            advisory_type=d["spec"]["data"]["releaseNotes"]["type"],
            cves=cves,
        )

    print(f"\n==> Copying snapshots, config.yaml, and CHANGELOG.md to production...")
    for src in sorted(staging_dir.glob("*-snapshot.yaml")):
        shutil.copy2(src, prod_dir / src.name)
        print(f"Copied: {src} → {prod_dir / src.name}")
    for name in ("config.yaml", "CHANGELOG.md"):
        src = staging_dir / name
        if src.exists():
            shutil.copy2(src, prod_dir / name)
            print(f"Copied: {src} → {prod_dir / name}")

    print("\n==> Production promotion complete. Open a PR with the production/ files; they will be applied to the cluster on merge.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Promote a release candidate to staging or production")
    sub = parser.add_subparsers(dest="target", required=True)

    stage_p = sub.add_parser("staging", help="Promote candidate to staging")
    stage_p.add_argument("--candidate", required=True, help="Candidate build tag, e.g. v1.22.5-1")
    stage_p.add_argument("--advisory-type", default="", choices=["RHSA", "RHEA", "RHBA"],
                         help="Override advisory type in release YAMLs (default: keep generated value)")
    stage_p.add_argument("--components", nargs="+", default=["containers"],
                         choices=["containers", "cli", "chart"],
                         help="Components to generate release CRs for (default: containers)")

    prod_p = sub.add_parser("production", help="Promote from staging to production")
    prod_p.add_argument("--candidate", required=True, help="Candidate build tag, e.g. v1.22.5-1")

    args = parser.parse_args()

    if args.target == "staging":
        cmd_staging(args.candidate, getattr(args, "advisory_type", ""),
                    set(args.components))
    else:
        cmd_production(args.candidate)


if __name__ == "__main__":
    main()
