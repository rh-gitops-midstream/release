#!/bin/bash
# Regenerate the operator helm charts from an operator bundle image:
#   helm-charts/openshift-gitops-operator       templates + values
#   helm-charts/openshift-gitops-operator-crds  CRDs (crds/); the operator
#                                               chart depends on it via file://
#
# Usage: hack/update-helm-chart.sh <bundle-image>
#        hack/update-helm-chart.sh --check-flags
#   --check-flags only verifies kubectl-catalog has every flag used below;
#   CI runs it at install time so a bad pin fails before the bundle wait.
#   Reads config.yaml (release.version, release.olm.channel) from the repo root.
#   PULL_SECRET overrides the registry auth file (default ~/.docker/config.json).
#   OUTPUT_DIR, when set, receives both validated charts instead of the repo
#   (repo left untouched) - for inspecting the generated output.
#
# Requires: kubectl-catalog, yq (v4), helm.
set -euo pipefail

cd "$(dirname "$0")/.."

CHART_DIR="helm-charts/openshift-gitops-operator"
CHART_YAML="${CHART_DIR}/Chart.yaml"
CRDS_CHART="openshift-gitops-operator-crds"
CRDS_DIR="helm-charts/${CRDS_CHART}"
CRDS_YAML="${CRDS_DIR}/Chart.yaml"

# GNU and BSD sed disagree on `-i`; a backup suffix works on both.
# Usage: sed_i <file> <sed-expression>
sed_i() { sed -i.bak "$2" "$1" && rm -f "$1.bak"; }

check_flags() {
  # Capture help first: piping into `grep -q` under pipefail SIGPIPEs
  # kubectl-catalog on early match and reports a false "has no flag".
  local help flag
  help=$(kubectl-catalog generate --help)
  for flag in --bundle --output-format --chart-name --env --pull-secret --output; do
    # Word boundary: plain substring would let --output match --output-format.
    grep -qE -- "${flag}([^-[:alnum:]_]|$)" <<<"${help}" || {
      echo "kubectl-catalog has no ${flag}"
      exit 1
    }
  done
}

if [[ "${1:-}" == "--check-flags" ]]; then
  check_flags
  echo "kubectl-catalog has all required flags."
  exit 0
fi

BUNDLE_IMAGE="${1:?usage: $0 <bundle-image> | --check-flags}"
PULL_SECRET="${PULL_SECRET:-$HOME/.docker/config.json}"
[[ -r "${PULL_SECRET}" ]] || {
  echo "Pull secret file '${PULL_SECRET}' not found or unreadable (set PULL_SECRET)."
  exit 1
}

# An empty tag ("...bundle:") makes kubectl-catalog fall back to `latest` and
# report a misleading 404 "authentication failed".
if [[ ! "${BUNDLE_IMAGE}" =~ (:[^/:]+|@sha256:[0-9a-f]+)$ ]]; then
  echo "Bundle image '${BUNDLE_IMAGE}' has no tag or digest."
  exit 1
fi

# ── Preflight: everything that can fail before the chart is touched ──
check_flags

# Same source the workflow uses for the bundle tag (v<release.version>), so
# chart version and bundle cannot disagree.
VERSION=$(yq -r '.release.version' config.yaml)
if [[ ! "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Unexpected release.version '${VERSION}' in config.yaml"
  exit 1
fi

# In --bundle mode kubectl-catalog emits empty channel/catalog-ref
# annotations, so the committed Chart.yaml is kept and patched:
#  - channel from config.yaml (same source as hack/generate-catalog.py),
#    dropping the floating "latest" entry the chart doesn't track
#  - catalog-ref is not carried (no catalog in --bundle mode)
CHANNEL=$(yq -r '.release.olm.channel' config.yaml \
  | tr ',' '\n' | tr -d ' "' | grep -vx 'latest' | head -1 || true)
if [[ -z "${CHANNEL}" || "${CHANNEL}" == "null" ]]; then
  echo "Could not determine channel from config.yaml (.release.olm.channel)"
  exit 1
fi

# CHANNEL is spliced into a sed expression below; keep it to safe characters.
if [[ ! "${CHANNEL}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "Unexpected channel '${CHANNEL}' in config.yaml (.release.olm.channel)"
  exit 1
fi

# sed only rewrites lines that already exist - a missing key would be a
# silent no-op, so require each one up front.
for Y in "${CHART_YAML}" "${CRDS_YAML}"; do
  for KEY in '^version:' '^appVersion:' 'kubectl-catalog.io/channel:'; do
    grep -q "${KEY}" "${Y}" || {
      echo "${Y} has no line matching '${KEY}'; refusing to update it silently."
      exit 1
    }
  done
done
DEP=$(yq -r ".dependencies[] | select(.name == \"${CRDS_CHART}\") | .name" "${CHART_YAML}")
[[ "${DEP}" == "${CRDS_CHART}" ]] || {
  echo "${CHART_YAML} has no '${CRDS_CHART}' dependency; refusing to update it silently."
  exit 1
}

# ── Generate ─────────────────────────────────────────────────────────
OUT=$(mktemp -d)
trap 'rm -rf "${OUT}"' EXIT

# The positional arg is the OLM package name; the bundle goes in --bundle.
# --bundle is mutually exclusive with --channel/--catalog/--ocp-version.
# --env bakes ENABLE_CONVERSION_WEBHOOK=false in as the template default.
kubectl-catalog generate openshift-gitops-operator \
  --bundle "${BUNDLE_IMAGE}" \
  --output-format helm \
  --chart-name openshift-gitops-operator \
  --env "ENABLE_CONVERSION_WEBHOOK=false" \
  --pull-secret "${PULL_SECRET}" \
  --output "${OUT}"

echo "kubectl-catalog output:"
find "${OUT}" -type f | sort

# Non-empty, not merely present: an empty crds/ or templates/ would wipe
# the chart on copy and still satisfy `helm lint`.
for REQUIRED in crds templates; do
  find "${OUT}/${REQUIRED}" -type f -name '*.yaml' 2>/dev/null | grep -q . || {
    echo "kubectl-catalog produced no manifests in ${REQUIRED}/; aborting before touching the chart."
    exit 1
  }
done
[[ -s "${OUT}/values.yaml" ]] || {
  echo "kubectl-catalog produced no values.yaml; aborting before touching the chart."
  exit 1
}

# Patch the generated output in the temp dir, so a failing edit leaves
# the committed chart untouched.

# GitopsService CRD is not shipped.
rm -f "${OUT}"/crds/gitopsservices*.yaml

# ArgoCD CRD: drop the conversion webhook (no webhook service backs it in
# this chart) and the deprecated v1alpha1 version it would convert.
ARGOCD_CRD="${OUT}/crds/argocds.argoproj.io.yaml"
yq -i 'del(.spec.conversion)' "${ARGOCD_CRD}"
yq -i 'del(.spec.versions[] | select(.name == "v1alpha1"))' "${ARGOCD_CRD}"

# GitopsService CRD is dropped from crds/; drop it from NOTES too.
sed_i "${OUT}/templates/NOTES.txt" '/- gitopsservices\.pipelines\.openshift\.io/d'

# ── Stage the charts ─────────────────────────────────────────────────
# Build and validate both new charts in the temp dir; the committed charts
# are only touched after everything passed, so a failure leaves them intact.
# Staged as siblings so the operator chart's file://../ dependency resolves.
# templates/ is generated wholesale (_helpers.tpl and NOTES.txt included).
# values.yaml carries the bundle's image digests (image.manager,
# operatorImageEnv.*). Skipping it ships new templates against stale images.
STAGE="${OUT}/stage"
S_OP="${STAGE}/openshift-gitops-operator"
S_CRDS="${STAGE}/${CRDS_CHART}"
mkdir -p "${S_OP}" "${S_CRDS}"

cp -r "${OUT}/templates" "${S_OP}/templates"
cp "${OUT}/values.yaml" "${S_OP}/values.yaml"
cp -r "${OUT}/crds" "${S_CRDS}/crds"
for SRC_DST in "${CHART_DIR}:${S_OP}" "${CRDS_DIR}:${S_CRDS}"; do
  SRC="${SRC_DST%%:*}" DST="${SRC_DST#*:}"
  cp "${SRC}/Chart.yaml" "${DST}/Chart.yaml"
  for F in .helmignore README.md; do
    [[ -e "${SRC}/${F}" ]] && cp "${SRC}/${F}" "${DST}/"
  done
done
# CRD-only chart: its values.yaml is static, not generated.
cp "${CRDS_DIR}/values.yaml" "${S_CRDS}/values.yaml"

for Y in "${S_OP}/Chart.yaml" "${S_CRDS}/Chart.yaml"; do
  sed_i "${Y}" "s/^version:.*/version: ${VERSION}/"
  sed_i "${Y}" "s/^appVersion:.*/appVersion: ${VERSION}/"
  sed_i "${Y}" "s|kubectl-catalog.io/channel:.*|kubectl-catalog.io/channel: ${CHANNEL}|"
  # Render description as a literal block (real newlines, no "\n" escapes).
  # The string value is unchanged, only its style, so reruns produce no diff.
  yq -i '.description style="literal"' "${Y}"
done
# Operator pins the CRD chart at the same version.
yq -i "(.dependencies[] | select(.name == \"${CRDS_CHART}\")).version = \"${VERSION}\"" "${S_OP}/Chart.yaml"
# No catalog in --bundle mode, so no catalog-ref to carry.
yq -i 'del(.annotations."kubectl-catalog.io/catalog-ref")' "${S_CRDS}/Chart.yaml"
echo "Chart.yaml (both): version ${VERSION}, channel ${CHANNEL}"

# ── Validate (staged copy) ───────────────────────────────────────────
helm lint "${S_CRDS}"
# Resolves file://../ into charts/ + Chart.lock; both stay in the temp dir.
helm dependency build --skip-refresh "${S_OP}"
helm lint "${S_OP}"
# --include-crds: render the subchart's crds/ too, so a broken CRD fails here.
helm template release-test "${S_OP}" --include-crds > /dev/null
rm -rf "${S_OP}/charts" "${S_OP}/Chart.lock"

# ── Install ──────────────────────────────────────────────────────────
if [[ -n "${OUTPUT_DIR:-}" ]]; then
  mkdir -p "${OUTPUT_DIR}"
  cp -r "${S_OP}" "${S_CRDS}" "${OUTPUT_DIR}/"
  echo "Charts written to ${OUTPUT_DIR} (repo untouched)"
  exit 0
fi

# CRDs live only in the CRD chart; drop any stray crds/ in the operator chart.
rm -rf "${CHART_DIR}/crds" "${CHART_DIR}/templates" "${CRDS_DIR}/crds"
cp -r "${S_OP}/templates" "${CHART_DIR}/templates"
cp "${S_OP}/values.yaml" "${CHART_DIR}/values.yaml"
cp "${S_OP}/Chart.yaml" "${CHART_YAML}"
cp -r "${S_CRDS}/crds" "${CRDS_DIR}/crds"
cp "${S_CRDS}/Chart.yaml" "${CRDS_YAML}"
echo "Charts updated: ${CHART_DIR}, ${CRDS_DIR}"
