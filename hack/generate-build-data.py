#!/usr/bin/env python3
"""Generate build metadata files for a release candidate build.

Usage:
  python3 hack/generate-build-data.py --commit <sha> [--snapshot-file <path>]
  python3 hack/generate-build-data.py --chart-snapshot-file <path>

Reads BUILD from ./BUILD and config from ./config.yaml in the current directory.
Writes releases/<version>/candidates/<build>/{COMMIT,BUILD,config.yaml,CHANGELOG.md}.
Prunes old candidates to keep only the last 10.
"""

import argparse
import io
import re
import shutil
import sys
from pathlib import Path

from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True


def parse_build_ver(name):
    """Parse v99.99.99-77 into a sortable tuple (99, 99, 99, 77)."""
    m = re.search(r'v(\d+)\.(\d+)\.(\d+)-(\d+)', name)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0, 0)


def load_config_from_dir(candidate_dir):
    """Return parsed config.yaml stored inside a candidate/production directory."""
    config_file = candidate_dir / "config.yaml"
    if not config_file.exists():
        return None
    return yaml.load(config_file.read_text())


def sources_map(config):
    """Return {path: source_dict} from a config's sources list."""
    return {s["path"]: s for s in config.get("sources", [])} if config else {}


_SNAPSHOT_RUNTIME_FIELDS = {
    "resourceVersion", "uid", "ownerReferences", "managedFields",
    "generation", "selfLink", "creationTimestamp",
}


def clean_snapshot(snap_data):
    """Strip cluster-managed runtime fields, annotations, and labels."""
    meta = snap_data.get("metadata") or {}
    for field in _SNAPSHOT_RUNTIME_FIELDS:
        meta.pop(field, None)
    meta.pop("annotations", None)
    meta.pop("labels", None)
    snap_data.pop("status", None)
    return snap_data


def make_snapshot_name(build, snapshot_type=""):
    """Return a predictable snapshot name: gitops-x-y-z-n-snapshot."""
    build_ver = build.lstrip("v").replace(".", "-")
    if snapshot_type:
        return f"gitops-{build_ver}-{snapshot_type}-snapshot"
    return f"gitops-{build_ver}-snapshot"


def get_component_type(component):
    """Classify a component as 'cli', 'chart', 'bundle', or 'container' using dockerfileUrl."""
    source = component.get("source") or {}
    git = source.get("git") or {}
    dockerfile_url = git.get("dockerfileUrl") or source.get("dockerfileUrl", "")
    name = component.get("name", "")
    if dockerfile_url.startswith("clis/"):
        return "cli"
    if not dockerfile_url and "chart" in name:
        return "chart"
    if "bundle" in name:
        return "bundle"
    return "container"


def filter_components(snap_data, exclude_types):
    """Remove components whose type is in exclude_types from spec.components."""
    components = (snap_data.get("spec") or {}).get("components") or []
    snap_data["spec"]["components"] = [
        c for c in components if get_component_type(c) not in exclude_types
    ]



def find_latest_candidate(candidates_dir, exclude=""):
    """Return (dir_name, dir_path) of the most recent candidate, or (None, None)."""
    if not candidates_dir.exists():
        return None, None
    subdirs = [d for d in candidates_dir.iterdir() if d.is_dir() and d.name != exclude]
    if not subdirs:
        return None, None
    subdirs.sort(key=lambda d: parse_build_ver(d.name))
    latest = subdirs[-1]
    return latest.name, latest


def diff_cell(cur_commit, ref_map, path, url):
    """Produce a markdown table cell linking to the GitHub commit diff."""
    if ref_map is None:
        return "—"
    prev = (ref_map.get(path) or {}).get("commit", "")
    if not prev or prev == cur_commit:
        return "no change"
    owner_repo = url.replace("https://github.com/", "")
    if owner_repo.endswith(".git"):
        owner_repo = owner_repo[:-4]
    return f"[changes](https://github.com/{owner_repo}/compare/{prev[:7]}...{cur_commit[:7]})"


def make_table(sources, ref_map):
    """Build a markdown component table for the given reference source map."""
    rows = [
        "| Component | Ref | Diff | Auto-update |",
        "|-----------|-----|------|-------------|",
    ]
    for src in sources:
        path = src["path"]
        component = path.split("/")[-1]
        cur_ref = str(src.get("ref", "")).strip("'\"")
        cur_commit = str(src.get("commit", "")).strip("'\"")
        cur_commit_short = cur_commit[:7] if cur_commit else "?"
        url = str(src.get("url", "")).strip("'\"")
        auto_update = "✓" if src.get("auto-update") else "—"

        component_cell = f"[{component}]({url})" if url else component

        prev_src = (ref_map or {}).get(path, {})
        prev_ref = str(prev_src.get("ref", "")).strip("'\"")
        prev_commit = str(prev_src.get("commit", "")).strip("'\"")
        prev_commit_short = prev_commit[:7] if prev_commit else ""

        if prev_ref and prev_ref != cur_ref:
            ref_cell = f"{prev_ref} ({prev_commit_short}) → {cur_ref} ({cur_commit_short})"
        elif prev_commit_short and prev_commit_short != cur_commit_short:
            ref_cell = f"{cur_ref} ({prev_commit_short} → {cur_commit_short})"
        else:
            ref_cell = f"{cur_ref} ({cur_commit_short})"

        diff = diff_cell(cur_commit, ref_map, path, url)
        rows.append(f"| {component_cell} | {ref_cell} | {diff} | {auto_update} |")
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description="Generate release candidate build metadata")
    parser.add_argument("--commit", default="", help="Bundle merge commit SHA")
    parser.add_argument("--snapshot-file", default="", help="Path to bundle/CLI Konflux snapshot YAML")
    parser.add_argument("--chart-snapshot-file", default="", help="Path to helm chart Konflux snapshot YAML")
    args = parser.parse_args()

    if not args.commit and not args.chart_snapshot_file:
        parser.error("at least one of --commit or --chart-snapshot-file is required")

    commit_sha = args.commit.strip()

    build_file = Path("BUILD")
    if not build_file.exists():
        print("[error] BUILD file not found in current directory.", file=sys.stderr)
        sys.exit(1)
    build = build_file.read_text().strip()

    config_file = Path("config.yaml")
    if not config_file.exists():
        print("[error] config.yaml not found in current directory.", file=sys.stderr)
        sys.exit(1)
    release_config = yaml.load(config_file.read_text())

    version = str(release_config["release"]["version"]).strip("'\"")
    olm = release_config.get("release", {}).get("olm", {})
    replaces = str(olm.get("replaces", "")).strip("'\"")
    sources = release_config.get("sources", [])
    application = str(
        release_config.get("release", {}).get("konflux", {}).get("application", "")
    ).strip("'\"")

    candidates_dir = Path(f"releases/{version}/candidates")
    build_dir = candidates_dir / build

    # ── Write COMMIT, BUILD, config.yaml, and optional bundle SNAPSHOT ───────
    if commit_sha:
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "COMMIT").write_text(commit_sha + "\n")
        (build_dir / "BUILD").write_text(build + "\n")
        (build_dir / "config.yaml").write_bytes(config_file.read_bytes())
        print(f"Written: {build_dir / 'COMMIT'}")
        print(f"Written: {build_dir / 'BUILD'}")
        print(f"Written: {build_dir / 'config.yaml'}")

    snapshot_file_src = Path(args.snapshot_file.strip()) if args.snapshot_file.strip() else None
    snapshot = ""
    if snapshot_file_src and snapshot_file_src.exists():
        raw_snap_text = snapshot_file_src.read_text()
        build_dir.mkdir(parents=True, exist_ok=True)

        # Bundle snapshot: containers + bundle only (drop CLI and chart)
        bundle_snap = yaml.load(raw_snap_text)
        clean_snapshot(bundle_snap)
        bundle_snap["metadata"]["name"] = make_snapshot_name(build)
        filter_components(bundle_snap, {"cli", "chart"})
        snapshot = bundle_snap["metadata"]["name"]
        buf = io.StringIO()
        yaml.dump(bundle_snap, buf)
        (build_dir / "bundle-snapshot.yaml").write_text(buf.getvalue())
        print(f"Written: {build_dir / 'bundle-snapshot.yaml'}")

        # CLI snapshot: CLI only (drop containers, chart, and bundle)
        cli_snap = yaml.load(raw_snap_text)
        clean_snapshot(cli_snap)
        cli_snap["metadata"]["name"] = make_snapshot_name(build, "cli")
        filter_components(cli_snap, {"container", "chart", "bundle"})
        buf = io.StringIO()
        yaml.dump(cli_snap, buf)
        (build_dir / "cli-snapshot.yaml").write_text(buf.getvalue())
        print(f"Written: {build_dir / 'cli-snapshot.yaml'}")

    # ── Write optional chart SNAPSHOT and chart release files ────────────────
    chart_snapshot_file_src = Path(args.chart_snapshot_file.strip()) if args.chart_snapshot_file.strip() else None
    if chart_snapshot_file_src and chart_snapshot_file_src.exists():
        chart_snap = yaml.load(chart_snapshot_file_src.read_text())
        clean_snapshot(chart_snap)
        chart_snap["metadata"]["name"] = make_snapshot_name(build, "chart")
        filter_components(chart_snap, {"container", "cli", "bundle"})
        chart_snapshot = chart_snap["metadata"]["name"]
        buf = io.StringIO()
        yaml.dump(chart_snap, buf)
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "chart-snapshot.yaml").write_text(buf.getvalue())
        print(f"Written: {build_dir / 'chart-snapshot.yaml'}")

    if not commit_sha:
        return

    # ── Section B: Previous build candidate (same version) ───────────────────
    prev_cand_name, prev_cand_dir = find_latest_candidate(candidates_dir, exclude=build)
    prev_cand_sources = None
    if prev_cand_dir is not None:
        prev_cand_cfg = load_config_from_dir(prev_cand_dir)
        prev_cand_sources = sources_map(prev_cand_cfg)

    # ── Section A: Previous release (from olm.replaces) ──────────────────────
    prev_release_ver = None
    prev_release_sources = None
    prev_release_note = ""

    m = re.search(r'v(\d+\.\d+\.\d+)', replaces)
    if m:
        prev_release_ver = m.group(1)
        prev_rel_prod = Path(f"releases/{prev_release_ver}/production")
        prev_rel_cfg = load_config_from_dir(prev_rel_prod)
        prev_release_sources = sources_map(prev_rel_cfg)
        if prev_release_sources is None:
            prev_release_note = (
                "_Previous release production data not available in this repo "
                "(cross-stream upgrade or first build for this version)._\n\n"
            )

    # ── Generate CHANGELOG.md ─────────────────────────────────────────────────
    prev_cand_label = prev_cand_name or "—"
    prev_rel_label = f"v{prev_release_ver}" if prev_release_ver else "—"

    section_a_header = f"## Changes from previous release ({prev_rel_label})"
    section_b_header = f"## Changes from previous build candidate ({prev_cand_label})"

    snapshot_line = f"**Konflux snapshot:** `{snapshot}`  \n" if snapshot else ""
    changelog = (
        f"# Changelog for {build}\n\n"
        f"**Release version:** `{version}`  \n"
        f"**Previous operator release:** `{replaces}`  \n"
        f"**Previous build candidate:** `{prev_cand_label}`  \n"
        f"{snapshot_line}\n"
        f"{section_a_header}\n\n"
        f"{prev_release_note}"
        f"{make_table(sources, prev_release_sources)}\n\n"
        f"{section_b_header}\n\n"
        f"{make_table(sources, prev_cand_sources)}\n"
    )

    changelog_path = build_dir / "CHANGELOG.md"
    changelog_path.write_text(changelog)
    print(f"Written: {changelog_path}")

    # ── Prune: keep last 10 candidates ───────────────────────────────────────
    all_dirs = sorted(
        [d for d in candidates_dir.iterdir() if d.is_dir()],
        key=lambda d: parse_build_ver(d.name)
    )
    for d in all_dirs[:-10]:
        shutil.rmtree(d)
        print(f"Pruned old candidate: {d}")


if __name__ == "__main__":
    main()
