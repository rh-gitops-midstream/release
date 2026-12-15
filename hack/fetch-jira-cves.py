#!/usr/bin/env python3
"""Fetch CVE Jira issues for a release version and map them to Konflux component names.

Usage (standalone):
  JIRA_TOKEN=<pat> python3 hack/fetch-jira-cves.py --version 1.22.7

Importable:
  from hack.fetch_jira_cves import fetch_cves
  cves = fetch_cves(version="1.22.7", ver_slug="1-22", tekton_dir=Path(".tekton"))

Returns a list of dicts: [{"key": "CVE-2026-12345", "component": "argocd-1-22"}, ...]

Embargo safety
--------------
Issues whose summary contains "EMBARGO" (case-insensitive) are silently skipped.
No CVE ID, summary, or any other detail from embargoed issues is ever logged or written.
Only the final count is printed: "Skipped N embargoed issue(s)."
If N > 0 the function raises EmbargoCVEFound so the caller can halt promotion.
"""

import argparse
import json
import os
import re
import sys
import urllib.request
import urllib.parse
from pathlib import Path

JIRA_URL_DEFAULT = "https://redhat.atlassian.net"
MAX_RESULTS = 500

# Regex to parse: "CVE-2026-147505 openshift-gitops-1/argocd-rhel9: some description [gitops-1.22]"
# Group 1 = CVE ID, Group 2 = image repository name (may contain / namespace prefix)
_CVE_RE = re.compile(
    r'^(CVE-\d{4}-\d+)\s+(?:[^/\s]+/)?([^:\s]+)\s*:'
)


class EmbargoCVEFound(Exception):
    pass


def _build_component_map(tekton_dir: Path) -> dict[str, str]:
    """
    Read all *-push.yaml files in tekton_dir and build:
      {image_repo_name: component_stem}

    e.g. {"argocd-rhel9": "argocd", "gitops-rhel9-operator": "gitops-operator"}
    """
    mapping: dict[str, str] = {}
    comp_re  = re.compile(r'appstudio\.openshift\.io/component:\s+(\S+)')
    image_re = re.compile(r'name:\s+output-image\s*\n\s+value:\s+quay\S+/([^:{\s]+)')

    for f in sorted(tekton_dir.glob("*-push.yaml")):
        text = f.read_text()
        comp_m  = comp_re.search(text)
        image_m = image_re.search(text)
        if not (comp_m and image_m):
            continue
        comp_name  = comp_m.group(1)           # e.g. "argocd-main"
        image_repo = image_m.group(1)           # e.g. "argocd-rhel9"
        # strip the branch/version suffix from the component label (last segment after final '-')
        # "argocd-main" → "argocd", "gitops-operator-main" → "gitops-operator"
        comp_stem = comp_name.rsplit("-", 1)[0]
        mapping[image_repo] = comp_stem

    return mapping


def _jira_search(jql: str, token: str, jira_url: str) -> list[dict]:
    """Call Jira REST API /search and return all matching issues."""
    base = f"{jira_url.rstrip('/')}/rest/api/2/search"
    issues: list[dict] = []
    start_at = 0

    while True:
        params = urllib.parse.urlencode({
            "jql":        jql,
            "fields":     "summary",
            "maxResults": MAX_RESULTS,
            "startAt":    start_at,
        })
        req = urllib.request.Request(
            f"{base}?{params}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())

        issues.extend(data.get("issues", []))
        total = data.get("total", 0)
        start_at += len(data.get("issues", []))
        if start_at >= total:
            break

    return issues


def fetch_cves(
    version: str,
    ver_slug: str,
    tekton_dir: Path = Path(".tekton"),
    jira_url: str = "",
) -> list[dict]:
    """
    Query Jira for CVE issues fixed in `version`, map to component names, return sorted list.

    Parameters
    ----------
    version    : release version string, e.g. "1.22.7"
    ver_slug   : major-minor slug, e.g. "1-22"
    tekton_dir : path to .tekton directory (for component name mapping)
    jira_url   : Jira base URL; defaults to JIRA_URL env var or https://redhat.atlassian.net

    Raises EmbargoCVEFound if any embargoed issues are detected.
    """
    token = os.environ.get("JIRA_TOKEN", "").strip()
    if not token:
        print("[warn] JIRA_TOKEN not set — skipping CVE fetch.", file=sys.stderr)
        return []

    url = jira_url or os.environ.get("JIRA_URL", JIRA_URL_DEFAULT)

    jql = (
        'project = "OpenShift GitOps"'
        ' AND type = Vulnerability'
        ' AND status in ("Closed", "Release Pending", "Review")'
        f' AND fixVersion = {version}'
        ' AND (Labels = EMPTY OR labels NOT in ("no-errata"))'
    )

    print(f"Fetching CVEs from Jira for fixVersion={version} ...", flush=True)
    try:
        issues = _jira_search(jql, token, url)
    except Exception as exc:
        print(f"[warn] Jira query failed: {exc} — skipping CVE fetch.", file=sys.stderr)
        return []

    print(f"  {len(issues)} issue(s) returned.", flush=True)

    comp_map = _build_component_map(tekton_dir)

    seen_cves: set[str] = set()
    cve_list: list[dict] = []
    embargo_count = 0

    for issue in issues:
        summary = (issue.get("fields") or {}).get("summary") or ""

        # Embargo gate — check BEFORE any other processing
        if "EMBARGO" in summary.upper():
            embargo_count += 1
            continue

        m = _CVE_RE.match(summary.strip())
        if not m:
            print(f"  [skip] Cannot parse CVE from summary (non-standard format)")
            continue

        cve_id    = m.group(1)   # e.g. "CVE-2026-147505"
        image_repo = m.group(2)  # e.g. "argocd-rhel9"

        comp_stem = comp_map.get(image_repo)
        if comp_stem is None:
            print(f"  [warn] {cve_id}: image '{image_repo}' not in component map — using 'unknown'")
            comp_stem = "unknown"

        component = f"{comp_stem}-{ver_slug}"

        key = (cve_id, component)
        if key in seen_cves:
            continue
        seen_cves.add(key)

        cve_list.append({"key": cve_id, "component": component})
        print(f"  [ok]  {cve_id}  →  {component}")

    # Report embargo count without revealing any details
    if embargo_count > 0:
        print(f"\n[!] Skipped {embargo_count} embargoed issue(s).", file=sys.stderr)
        print(
            "    Embargoed CVEs must be added manually after the embargo is lifted.",
            file=sys.stderr,
        )
        raise EmbargoCVEFound(embargo_count)

    cve_list.sort(key=lambda e: (e["component"], e["key"]))
    print(f"  {len(cve_list)} unique CVE(s) collected.")
    return cve_list


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch CVE Jira issues for a release version")
    parser.add_argument("--version",    required=True, help="Release version, e.g. 1.22.7")
    parser.add_argument("--tekton-dir", default=".tekton", help="Path to .tekton directory")
    parser.add_argument("--jira-url",   default="",    help="Jira base URL (overrides JIRA_URL env)")
    args = parser.parse_args()

    version    = args.version
    major, minor = version.split(".")[:2]
    ver_slug   = f"{major}-{minor}"
    tekton_dir = Path(args.tekton_dir)

    try:
        cves = fetch_cves(version, ver_slug, tekton_dir, args.jira_url)
    except EmbargoCVEFound:
        sys.exit(1)

    print(json.dumps(cves, indent=2))


if __name__ == "__main__":
    main()
