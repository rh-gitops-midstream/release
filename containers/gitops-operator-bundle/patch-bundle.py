from ruamel.yaml import YAML
from pathlib import Path
import subprocess
import json
import sys

# --- Skopeo check ---
try:
    subprocess.run(["skopeo", "--version"], check=True, capture_output=False)
except FileNotFoundError:
    print("[error] 'skopeo' is not installed. Please install skopeo >= 1.18.0.")
    sys.exit(1)

# --- Helpers ---

def get_digest(image: str) -> str:
    print(f"Fetching sha256 digest for {image}...")
    output = subprocess.run(
        ["skopeo", "inspect", "--override-os", "linux", "--override-arch", "amd64", f"docker://{image}"],
        capture_output=True, text=True, check=True
    )
    digest = json.loads(output.stdout)["Digest"]
    return digest

def merge_env(existing, new):
    """Merge two env lists, dedup by name (last-wins)."""
    merged = {e['name']: e for e in existing}
    for e in new:
        merged[e['name']] = e
    return list(merged.values())

# --- YAML setup ---

yaml = YAML()
yaml.preserve_quotes = True
yaml.width = 100000
yaml.indent(mapping=2, sequence=4, offset=2)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_FILE = REPO_ROOT / "config.yaml"
CSV_FILE = REPO_ROOT / "containers/gitops-operator-bundle/bundle/manifests/gitops-operator.clusterserviceversion.yaml"
METADATA_FILE = REPO_ROOT / "containers/gitops-operator-bundle/bundle/metadata/annotations.yaml"
DOCKERFILE = REPO_ROOT / "containers/gitops-operator-bundle/Dockerfile"

# --- Load config ---

with CONFIG_FILE.open() as file:
    config = yaml.load(file)

images = {}
replacements = {}

# --- Load images ---

for img in config.get('externalImages', []):
    images[img['name']] = f"{img['image']}:{img['version']}"

tag = config.get('release', {}).get('konflux', {}).get('branch', 'latest')
for img in config.get('konfluxImages', []):
    images[img['name']] = f"{img['buildRef']}:{tag}"
    replacements[img['buildRef']] = img['releaseRef']

# --- Convert to digests ---

for id, img in list(images.items()):
    base = img.split(":")[0]
    if "gitops-operator-bundle" in base:
        print(f">>> Skipping digest conversion for {base} as it is a bundle image.")
        continue
    digest = get_digest(img)
    image_ref = replacements.get(base, base)
    images[id] = f"{image_ref}@{digest}"
    print(f">>> Final Image: {images[id]}")

# --- relatedImages and env ---

relatedImages = [
    {'name': 'manager', 'image': images['gitops-operator']},
    {'name': 'argocd_dex_image', 'image': images['dex']},
    {'name': 'backend_image', 'image': images['gitops']},
    {'name': 'argocd_image', 'image': images['argocd']},
    {'name': 'argocd_redis_image', 'image': images['redis']},
    {'name': 'argocd_redis_ha_proxy_image', 'image': images['haproxy']},
    {'name': 'gitops_console_plugin_image', 'image': images['console-plugin']},
    {'name': 'gitops_console_plugin_image_pf5', 'image': images['console-plugin-4-18']},
    {'name': 'rollouts_extension_image', 'image': images['argocd-extenstions']},
    {'name': 'argo_rollouts_image', 'image': images['argo-rollouts']},
    {'name': 'must_gather_image', 'image': images['must-gather']},
    {'name': 'argocd_principal_image', 'image': images['argocd-agent']},
    {'name': 'argocd_agent_image', 'image': images['argocd-agent']},
    {'name': 'argocd_image_updater_image', 'image': images['argocd-image-updater']},
    {'name': 'promoter_extension_image', 'image': images['argocd-promoter-extension']},
    {'name': 'gitops_promoter_image', 'image': images['gitops-promoter']},
]

new_env = [
    {'name': 'ARGOCD_CLUSTER_CONFIG_NAMESPACES', 'value': 'openshift-gitops'},
    {'name': 'CLUSTER_SCOPED_ARGO_ROLLOUTS_NAMESPACES', 'value': 'openshift-gitops'},
    {'name': 'ENABLE_CONVERSION_WEBHOOK', 'value': 'true'},
    {'name': 'RELATED_IMAGE_ARGOCD_DEX_IMAGE', 'value': images['dex']},
    {'name': 'ARGOCD_DEX_IMAGE', 'value': images['dex']},
    {'name': 'RELATED_IMAGE_BACKEND_IMAGE', 'value': images['gitops']},
    {'name': 'BACKEND_IMAGE', 'value': images['gitops']},
    {'name': 'RELATED_IMAGE_ARGOCD_IMAGE', 'value': images['argocd']},
    {'name': 'ARGOCD_IMAGE', 'value': images['argocd']},
    {'name': 'ARGOCD_REPOSERVER_IMAGE', 'value': images['argocd']},
    {'name': 'RELATED_IMAGE_ARGOCD_REDIS_IMAGE', 'value': images['redis']},
    {'name': 'ARGOCD_REDIS_IMAGE', 'value': images['redis']},
    {'name': 'ARGOCD_REDIS_HA_IMAGE', 'value': images['redis']},
    {'name': 'RELATED_IMAGE_ARGOCD_REDIS_HA_PROXY_IMAGE', 'value': images['haproxy']},
    {'name': 'ARGOCD_REDIS_HA_PROXY_IMAGE', 'value': images['haproxy']},
    {'name': 'RELATED_IMAGE_GITOPS_CONSOLE_PLUGIN_IMAGE', 'value': images['console-plugin']},
    {'name': 'GITOPS_CONSOLE_PLUGIN_IMAGE', 'value': images['console-plugin']},
    {'name': 'RELATED_IMAGE_GITOPS_CONSOLE_PLUGIN_IMAGE_PF5', 'value': images['console-plugin-4-18']},
    {'name': 'GITOPS_CONSOLE_PLUGIN_IMAGE_PF5', 'value': images['console-plugin-4-18']},
    {'name': 'RELATED_IMAGE_ARGOCD_ROLLOUTS_IMAGE', 'value': images['argocd-extenstions']},
    {'name': 'ROLLOUTS_EXTENSION_IMAGE', 'value': images['argocd-extenstions']},
    {'name': 'RELATED_IMAGE_ARGO_ROLLOUTS_IMAGE', 'value': images['argo-rollouts']},
    {'name': 'ARGO_ROLLOUTS_IMAGE', 'value': images['argo-rollouts']},
    {'name': 'RELATED_IMAGE_MUST_GATHER_IMAGE', 'value': images['must-gather']},
    {'name': 'ARGOCD_PRINCIPAL_IMAGE', 'value': images['argocd-agent']},
    {'name': 'RELATED_IMAGE_ARGOCD_PRINCIPAL_IMAGE', 'value': images['argocd-agent']},
    {'name': 'ARGOCD_AGENT_IMAGE', 'value': images['argocd-agent']},
    {'name': 'RELATED_IMAGE_ARGOCD_AGENT_IMAGE', 'value': images['argocd-agent']},
    {'name': 'ARGOCD_IMAGE_UPDATER_IMAGE', 'value': images['argocd-image-updater']},
    {'name': 'RELATED_IMAGE_ARGOCD_IMAGE_UPDATER_IMAGE', 'value': images['argocd-image-updater']},
    {'name': 'RELATED_IMAGE_PROMOTER_EXTENSION_IMAGE', 'value': images['argocd-promoter-extension']},
    {'name': 'PROMOTER_EXTENSION_IMAGE', 'value': images['argocd-promoter-extension']},
    {'name': 'RELATED_IMAGE_GITOPS_PROMOTER_IMAGE', 'value': images['gitops-promoter']},
    {'name': 'GITOPS_PROMOTER_IMAGE', 'value': images['gitops-promoter']},
    {'name': 'GITOPS_AI_CONTROLLER_IMAGE', 'value': images['gitops-ai-controller']},
    {'name': 'GITOPS_AI_SKILLS_IMAGE', 'value': "registry.redhat.io/openshift-layered-ai/skills:latest"},
]

# --- OLM fields ---

package = "openshift-gitops-operator"
version = config.get('release', {}).get('version', '').removeprefix('v')
olm = config.get('release', {}).get('olm', {})
channel = olm.get('channel', '')
skip_range = olm.get('skip-range', '')
replaces = olm.get('replaces', '')

COMPONENT_SOURCES = [
    ('Argo CD',               'sources/argo-cd'),
    ('Argo Rollouts',         'sources/argo-rollouts'),
    ('Kustomize',             'sources/kustomize'),
    ('Helm',                  'sources/helm'),
    ('Dex',                   'sources/dex'),
    ('Rollouts Extension',    'sources/rollout-extension'),
    ('ArgoCD Agent',          'sources/argocd-agent'),
    ('ArgoCD Image Updater',  'sources/argocd-image-updater'),
    ('GitOps Promoter',       'sources/gitops-promoter'),
]

source_by_path = {s['path']: s for s in config.get('sources', [])}

components_table = "## Components\n\n| Component | Version |\n|---|---|\n"
for display_name, path in COMPONENT_SOURCES:
    src = source_by_path.get(path, {})
    ref = src.get('ref', 'unknown')
    short_commit = src.get('commit', '')[:7]
    version_str = f"{ref} ({short_commit})" if short_commit else ref
    components_table += f"| {display_name} | {version_str} |\n"
components_table += "\n"

# --- Patch Dockerfile ---

print(f"Patching Dockerfile: {DOCKERFILE}")
with DOCKERFILE.open() as file:
    dockerfile = file.readlines()

with DOCKERFILE.open("w") as file:
    for line in dockerfile:
        if line.startswith("LABEL operators.operatorframework.io.bundle.channels.v1="):
            file.write(f"LABEL operators.operatorframework.io.bundle.channels.v1={channel}\n")
        else:
            file.write(line)

# --- Patch Metadata ---

print(f"Patching metadata file: {METADATA_FILE}")
with METADATA_FILE.open() as file:
    metadata = yaml.load(file)
metadata['annotations']['operators.operatorframework.io.bundle.package.v1'] = package
metadata['annotations']['operators.operatorframework.io.bundle.channels.v1'] = channel
with METADATA_FILE.open("w") as file:
    yaml.dump(metadata, file)
print(">>> Metadata file patched successfully.")

# --- Drop the conversion stanza from the ArgoCD CRD ---
#
# Upstream's bundle ships argocds.argoproj.io with kubebuilder's conversion stanza (service
# openshift-gitops-operator-webhook-service, no caBundle). That stanza is for non-OLM installs. Under
# OLM the CSV's ConversionWebhook webhookdefinition owns spec.conversion: when OLM installs the CSV it
# writes its own Service (openshift-gitops-operator-controller-manager-service) and CA into the CRD.
#
# Shipping the kubebuilder stanza in the bundle makes upgrades fragile. On an upgrade catalog-operator
# applies the new CRD first, and olm-operator only rewrites spec.conversion once the new CSV installs.
# If the upgrade is interrupted between the two (seen on a test hub when catalog-operator was killed),
# the CRD is left pointing at the kubebuilder Service, whose name the OLM-issued certificate does not
# cover. Every retry then fails validating the existing ArgoCD CRs ("conversion webhook ... x509:
# certificate is valid for ...-controller-manager-service ..., not ...-webhook-service"), the InstallPlan
# fails and the upgrade can never finish without manual surgery.
#
# Without the stanza the bundle CRD defaults to strategy None for that window, so a retry can always
# proceed, and OLM still sets the webhook when the CSV installs. Removed as text, not by re-dumping the
# YAML, so the rest of the generated CRD stays byte-identical to upstream's.
ARGOCD_CRD_FILE = REPO_ROOT / "containers/gitops-operator-bundle/bundle/manifests/argoproj.io_argocds.yaml"
print(f"Removing spec.conversion from {ARGOCD_CRD_FILE}")
crd_lines = ARGOCD_CRD_FILE.read_text().splitlines(keepends=True)
out, skipping = [], False
for line in crd_lines:
    if line.rstrip("\n") == "  conversion:":
        skipping = True
        continue
    if skipping and (line.startswith("    ") or line.startswith("  - ") or not line.strip()):
        continue
    skipping = False
    out.append(line)
ARGOCD_CRD_FILE.write_text("".join(out))
with ARGOCD_CRD_FILE.open() as file:
    crd_check = yaml.load(file)
if 'conversion' in crd_check['spec'] or crd_check['spec'].get('group') != 'argoproj.io' or not crd_check['spec'].get('versions'):
    print("[error] failed to remove spec.conversion cleanly from the ArgoCD CRD")
    sys.exit(1)
print(">>> ArgoCD CRD conversion stanza removed (OLM sets it when the CSV installs).")

# --- Patch CSV ---

print(f"Patching CSV file: {CSV_FILE}")
with CSV_FILE.open() as file:
    csv = yaml.load(file)
csv['metadata'].setdefault('labels', {})

csv['metadata']['annotations']['operators.openshift.io/valid-subscription'] = '["OpenShift Container Platform", "OpenShift Platform Plus"]'
csv['metadata']['annotations']['operators.operatorframework.io/internal-objects'] = '["gitopsservices.pipelines.openshift.io"]'
csv['metadata']['annotations']['operators.openshift.io/must-gather-image'] = images['must-gather']
csv['metadata']['annotations']['features.operators.openshift.io/fips-compliant'] = 'true'
csv['metadata']['annotations']['features.operators.openshift.io/cnf'] = 'false'
csv['metadata']['annotations']['features.operators.openshift.io/cni'] = 'false'
csv['metadata']['annotations']['features.operators.openshift.io/csi'] = 'false'
csv['metadata']['labels']['operatorframework.io/os.linux'] = 'supported'
csv['metadata']['labels']['operatorframework.io/arch.amd64'] = 'supported'
csv['metadata']['labels']['operatorframework.io/arch.arm64'] = 'supported'
csv['metadata']['labels']['operatorframework.io/arch.ppc64le'] = 'supported'
csv['metadata']['labels']['operatorframework.io/arch.s390x'] = 'supported'
csv['spec']['maturity'] = 'GA'
csv['spec']['maintainers'] = [{'email': 'team-gitops@redhat.com', 'name': 'OpenShift GitOps Team'}]

csv['metadata']['name'] = f"{package}.v{version}"
csv['metadata']['annotations']['olm.skipRange'] = skip_range
csv['spec']['version'] = version
csv['spec']['replaces'] = replaces

csv['spec']['description'] = (
    f"Red Hat OpenShift GitOps is a declarative continuous delivery platform based on [Argo CD]"
    f"(https://argoproj.github.io/argo-cd/). It enables teams to adopt GitOps principles for managing "
    f"cluster configurations and automating secure and repeatable application delivery across hybrid multi-cluster "
    f"Kubernetes environments. Following GitOps and infrastructure as code principles, you can store the configuration "
    f"of clusters and applications in Git repositories and use Git workflows to roll them out to the target clusters.\n\n"
    f"## Features\n"
    f"* Automated install and upgrades of Argo CD\n"
    f"* Manual and automated configuration sync from Git repositories to target OpenShift and Kubernetes clusters\n"
    f"* Support for the Helm and Kustomize templating tools\n"
    f"* Configuration drift detection and visualization on live clusters\n"
    f"* Audit trails of rollouts to the clusters\n"
    f"* Monitoring and logging integration with OpenShift\n"
    f"{components_table}"
    f"## How to Install \n"
    f"After installing the OpenShift GitOps operator, an instance  of Argo CD is installed in the `openshift-gitops` namespace which has sufficient privileges for managing cluster configurations. "
    f"You can create additional Argo CD instances using the `ArgoCD` custom resource within the desired namespaces.\n"
    f"```yaml\n"
    f"apiVersion: argoproj.io/v1beta1\nkind: ArgoCD\nmetadata:\n  name: argocd\nspec:\n  server:\n    route:\n      enabled: true\n```\n\n"
    f"OpenShift GitOps is a layered product on top of OpenShift that enables teams to adopt GitOps principles for managing cluster configurations and automating secure and repeatable application delivery across hybrid multi-cluster Kubernetes environments. OpenShift GitOps is built around Argo CD as the core upstream project and assists customers to establish an end-to-end application delivery workflow on GitOps principles.\n"
)

csv['metadata']['annotations']['containerImage'] = images['gitops-operator']
csv['spec']['install']['spec']['deployments'][0]['spec']['template']['spec']['containers'][0]['image'] = images['gitops-operator']
csv['spec']['relatedImages'] = relatedImages

# Merge env with deduplication
container0 = csv['spec']['install']['spec']['deployments'][0]['spec']['template']['spec']['containers'][0]
existing_env = container0.get('env', [])
container0['env'] = merge_env(existing_env, new_env)

with CSV_FILE.open("w") as file:
    yaml.dump(csv, file)
print(">>> CSV file patched successfully.")
