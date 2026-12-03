# Copyright 2024 Red Hat
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# ------------------------------------------------------------------------

####################################################################################################
# Rollouts Extensions UI stage
####################################################################################################
FROM registry.redhat.io/rhel9/go-toolset:1.27 as rollout-extensions

USER root

COPY sources/rollout-extension /app/rollout-extension
COPY sources/argocd-extension-installer/install.sh /app/install.sh

WORKDIR /app/rollout-extension/ui
RUN mkdir -p dist && mkdir -p resources

COPY containers/argocd-extensions/extensions-Rollout.js resources/extension-Rollout.js

RUN tar cvf dist/extension.tar resources

# Prepare the ubi9-micro root filesystem with the extra packages the runtime
# image needs. This runs in the builder stage (which has dnf).
RUN mkdir -p /mnt/rootfs
COPY --from=registry.access.redhat.com/ubi9/ubi-micro:latest / /mnt/rootfs
RUN dnf install \
    --installroot /mnt/rootfs \
    --releasever 9 \
    --config=/etc/dnf/dnf.conf \
    --noplugins \
    --setopt=reposdir=/etc/yum.repos.d \
    --setopt=varsdir=/etc/dnf/vars \
    --setopt=cachedir=/tmp/dnf-cache \
    --setopt install_weak_deps=0 \
    --setopt tsflags=nodocs \
    -y \
    jq \
    file \
    shadow-utils \
    tar \
    && \
    rm -rf /mnt/rootfs/var/cache/* /mnt/rootfs/var/log/* /mnt/rootfs/tmp/*


####################################################################################################
# Final Image
####################################################################################################
FROM registry.access.redhat.com/ubi9/ubi-micro

ARG USER=ext-installer
ARG CI_ROLLOUT_EXTENSION_VERSION
ENV HOME=/home/$USER

# Copy the modified root filesystem over the clean ubi9-micro base
COPY --from=rollout-extensions /mnt/rootfs /

WORKDIR $HOME

COPY --from=rollout-extensions /app/rollout-extension/ui/dist/extension.tar rollout-extension.tar
COPY --from=rollout-extensions /app/install.sh install.sh

ENV EXTENSIONS_DIR="/tmp/extensions"
ENV EXTENSION_NAME="Rollout"
ENV EXTENSION_VERSION=${CI_ROLLOUT_EXTENSION_VERSION}
ENV EXTENSION_URL="file://$HOME/rollout-extension.tar"

ENTRYPOINT ["./install.sh"]

LABEL \
    name="openshift-gitops-1/argocd-extensions-rhel9" \
    cpe="cpe:/a:redhat:openshift_gitops:1.24::el9" \
    License="Apache 2.0" \
    com.redhat.component="openshift-gitops-argocd-extensions-container" \
    com.redhat.delivery.appregistry="false" \
    summary="Red Hat OpenShift GitOps Argocd Extensions" \
    io.openshift.expose-services="" \
    io.openshift.tags="openshift,gitops,extensions,argocd" \
    io.k8s.display-name="Red Hat OpenShift GitOps ArgoCD Extensions" \
    maintainer="William Tam <wtam@redhat.com>" \
    description="Red Hat OpenShift GitOps ArgoCD Extensions" \
    io.k8s.description="Red Hat OpenShift GitOps ArgoCD Extensions"
