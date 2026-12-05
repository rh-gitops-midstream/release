# Copyright 2026 Red Hat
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
# Promoter Extension UI
####################################################################################################
FROM registry.redhat.io/rhel9/go-toolset:1.27 as promoter-extension

USER root

COPY sources/argocd-extension-installer/install.sh /app/install.sh

WORKDIR /app/promoter-extension/ui
RUN mkdir -p dist && mkdir -p resources

COPY containers/argocd-promoter-extension/extension-promoter.js resources/extension-promoter.js

RUN tar cvf dist/extension.tar resources

# Prepare the ubi9-micro root filesystem with the extra packages the runtime
# image needs (install.sh uses them). This runs in the builder stage (which has
# dnf)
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
ARG CI_GITOPS_PROMOTER_VERSION
ENV HOME=/home/$USER

WORKDIR $HOME

# Copy the modified root filesystem over the clean ubi9-micro base
COPY --from=promoter-extension /mnt/rootfs /

COPY --from=promoter-extension /app/promoter-extension/ui/dist/extension.tar promoter-extension.tar
COPY --from=promoter-extension /app/install.sh install.sh

ENV EXTENSIONS_DIR="/tmp/extensions"
ENV EXTENSION_NAME="Promoter"
ENV EXTENSION_VERSION=${CI_GITOPS_PROMOTER_VERSION}
ENV EXTENSION_URL="file://$HOME/promoter-extension.tar"


ENTRYPOINT ["./install.sh"]

LABEL \
    name="openshift-gitops-1/argocd-promoter-extension-rhel9" \
    cpe="cpe:/a:redhat:openshift_gitops:1.24::el9" \
    License="Apache 2.0" \
    com.redhat.component="openshift-gitops-argocd-promoter-extension-container" \
    com.redhat.delivery.appregistry="false" \
    summary="Red Hat OpenShift GitOps Argo CD Promoter UI Extension" \
    io.openshift.expose-services="" \
    io.openshift.tags="openshift,gitops,extensions,argocd,gitops-promoter" \
    io.k8s.display-name="Red Hat OpenShift GitOps Argo CD Promoter UI Extension" \
    maintainer="William Tam <wtam@redhat.com>" \
    description="Red Hat OpenShift GitOps GitOps Promoter UI Extension" \
    io.k8s.description="Red Hat OpenShift GitOps Argo CD Promoter UI Extension"
