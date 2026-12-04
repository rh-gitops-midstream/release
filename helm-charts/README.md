# Helm charts for OpenShift GitOps

## Charts

| Chart | Updated by automation | Contents |
|-------|-----------------------|----------|
| `openshift-gitops-operator` | yes | Operator templates and `values.yaml`. Depends on `openshift-gitops-operator-crds` |
| `openshift-gitops-operator-crds` | yes | All CRDs in `crds/` (no templates) |

The operator chart pulls in the CRD chart as a local dependency
(`repository: file://../openshift-gitops-operator-crds`), pinned at the same
version. Installing the operator chart installs the CRDs too. You can also
install the CRD chart on its own.

Both charts are generated from the operator **bundle image** with
[`kubectl-catalog`](https://github.com/anandf/kubectl-catalog). Do not edit
`templates/` or `values.yaml` in the operator chart, or `crds/` in the CRD chart,
by hand: the next run overwrites them. The CRD chart's `values.yaml` is static and
is not regenerated.

> Helm installs files in `crds/` (including a subchart's `crds/`) on first install
> only. It never upgrades or deletes them on `helm upgrade`, so CRD changes must be
> applied separately on existing clusters (for example
> `kubectl apply -f helm-charts/openshift-gitops-operator-crds/crds/`).

## How it is updated

`hack/update-helm-chart.sh <bundle-image>` regenerates both charts.
CI runs it from `.github/workflows/update-helm-charts.yaml`, which is dispatched by
`build-release-candidate.yaml` for `main` and `release-1.23+`. The workflow opens one PR
that covers both chart directories.

The script:

1. Checks `kubectl-catalog` has the flags it needs, then reads `release.version` and
   the channel (first entry of `release.olm.channel` other than `latest`) from
   `config.yaml`. It also checks that both `Chart.yaml` files have the keys it rewrites,
   and that the operator chart declares the `openshift-gitops-operator-crds` dependency.
   Nothing is touched until these checks pass.
2. Runs `kubectl-catalog generate --bundle <image> --output-format helm
   --env ENABLE_CONVERSION_WEBHOOK=false` into a temp directory.
3. Patches the generated output:
   - removes the GitopsService CRD (`gitopsservices*.yaml`) and its line in `NOTES.txt`
   - in `argocds.argoproj.io.yaml`, removes `.spec.conversion` and the `v1alpha1` version
4. Stages both charts side by side in the temp directory, so the `file://../` dependency
   resolves:
   - operator chart: generated `templates/` and `values.yaml`
   - CRD chart: generated `crds/`, plus its existing static `values.yaml`
5. Updates both staged `Chart.yaml` files: `version` and `appVersion` from
   `release.version`, the `kubectl-catalog.io/channel` annotation from the channel, and
   `description` written as a literal block. It also sets the operator chart's
   `dependencies[openshift-gitops-operator-crds].version` to `release.version`.
   The `catalog-ref` annotation is removed, because bundle mode uses no catalog.
6. Runs `helm lint` on the CRD chart, then `helm dependency build --skip-refresh`,
   `helm lint` and `helm template --include-crds` on the operator chart. The generated
   `charts/` and `Chart.lock` stay in the temp directory.
7. Only if all of the above passed, copies the staged files into `helm-charts/`. It
   also removes any stray `crds/` in the operator chart. Any earlier failure leaves
   both charts untouched.

The workflow uses the bundle image
`quay.io/redhat-user-workloads/rh-openshift-gitops-tenant/gitops-operator-bundle:v<release.version>`
(for example `:v1.23.0`), waiting until that tag exists on quay.io.

## Run locally

Requires `kubectl-catalog` (build the commit pinned in `update-helm-charts.yaml`),
`yq` v4 (mikefarah), `helm`, and a pull secret that can read quay.io.

```sh
# one-time: install the pinned kubectl-catalog (see KUBECTL_CATALOG_COMMIT in the workflow)
go install github.com/anandf/kubectl-catalog@<commit>

# log in; the script reads ~/.docker/config.json unless PULL_SECRET is set
podman login quay.io --authfile ~/.docker/config.json

VERSION=$(yq -r '.release.version' config.yaml)
BUNDLE="quay.io/redhat-user-workloads/rh-openshift-gitops-tenant/gitops-operator-bundle:v${VERSION}"

# update helm-charts/ in place
hack/update-helm-chart.sh "${BUNDLE}"

# or write both charts to a directory and leave the repo untouched
OUTPUT_DIR=$(mktemp -d) hack/update-helm-chart.sh "${BUNDLE}"
```

The script edits the working tree only after the staged charts validate. To undo a
successful run: `git checkout helm-charts/ && git clean -fd helm-charts/`.

To render the operator chart locally, resolve the dependency first. Do not commit
the generated `charts/` or `Chart.lock`:

```sh
helm dependency build --skip-refresh helm-charts/openshift-gitops-operator
helm template test helm-charts/openshift-gitops-operator --include-crds
```

`hack/update-helm-chart.sh --check-flags` only verifies that `kubectl-catalog` supports
every flag the script uses.

## Generate manually (without the script)

Single chart with CRDs, from a catalog channel instead of a bundle:

```sh
kubectl-catalog generate openshift-gitops-operator --channel gitops-1.23 \
  --output-format helm --chart-name openshift-gitops-operator \
  --catalog quay.io/redhat-user-workloads/rh-openshift-gitops-tenant/catalog:v4.20 \
  --pull-secret ~/keys/pull-secret.txt
```

The output still needs the patches in step 3 above. You also have to split it into
the two charts by hand (move `crds/` into `openshift-gitops-operator-crds`). Only the
script does both.
