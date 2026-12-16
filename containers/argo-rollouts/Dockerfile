# Copyright 2023 Red Hat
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
# Argo Rollouts Openshift Routes Plugin Build stage which performs the actual build of Argo Rollouts binaries
####################################################################################################

FROM registry.redhat.io/rhel9/go-toolset:1.27 as rollouts-plugin-trafficrouter-openshift-build
USER root

COPY sources/rollouts-plugin-trafficrouter-openshift/ /go/src/github.com/argoproj/rollouts-plugin-trafficrouter-openshift
WORKDIR /go/src/github.com/argoproj/rollouts-plugin-trafficrouter-openshift/

ENV GOFLAGS="-mod=mod"
ENV CGO_ENABLED=0
ENV GOEXPERIMENT=strictfipsruntime

# Perform the build
RUN CGO_ENABLED=0 GOEXPERIMENT=strictfipsruntime go build -v -tags strictfipsruntime,no_openssl  -o ./dist/rollouts-plugin-trafficrouter-openshift .

####################################################################################################
# Argo Rollouts Build stage which performs the actual build of Argo Rollouts binaries
####################################################################################################

FROM registry.redhat.io/rhel9/go-toolset:1.27 AS argo-rollouts-build
USER root

COPY sources/argo-rollouts/ /go/src/github.com/argoproj/argo-rollouts
WORKDIR /go/src/github.com/argoproj/argo-rollouts/

ARG CI_ARGO_ROLLOUTS_VERSION
ARG CI_ARGO_ROLLOUTS_COMMIT
ENV GOFLAGS="-mod=mod"
ENV CGO_ENABLED=1
ENV GOEXPERIMENT=strictfipsruntime

# Perform the build
RUN CGO_ENABLED=0 GOEXPERIMENT=strictfipsruntime \
go build -v -ldflags "-X github.com/argoproj/argo-rollouts/utils/version.version=${CI_ARGO_ROLLOUTS_VERSION} \
  -X github.com/argoproj/argo-rollouts/utils/version.buildDate=$(date -u +'%Y-%m-%dT%H:%M:%SZ') \
  -X github.com/argoproj/argo-rollouts/utils/version.gitCommit=${CI_ARGO_ROLLOUTS_COMMIT} \
  -X github.com/argoproj/argo-rollouts/utils/version.gitTreeState=clean \
  -X github.com/argoproj/argo-rollouts/utils/version.gitTag=${CI_ARGO_ROLLOUTS_VERSION}" \
  -tags strictfipsruntime,no_openssl -o ./dist/rollouts-controller ./cmd/rollouts-controller

# build git-lfs
COPY sources/git-lfs/ /go/src/github.com/argoproj/git-lfs
WORKDIR /go/src/github.com/argoproj/git-lfs/
RUN ls -lha
ARG CI_GIT_LFS_COMMIT
RUN GOEXPERIMENT=strictfipsruntime CGO_ENABLED=0 \
 go build -ldflags="-w -s -X 'github.com/git-lfs/git-lfs/v3/config.Vendor=Red Hat Inc' \
 -X github.com/git-lfs/git-lfs/v3/config.GitCommit=${CI_GIT_LFS_COMMIT}" \
 -gcflags="" -tags strictfipsruntime,no_openssl -trimpath  -o ./bin/git-lfs ./git-lfs.go \


####################################################################################################
# Intermediate image to install packages into ubi9-micro rootfs
####################################################################################################
FROM registry.access.redhat.com/ubi9/ubi-minimal:latest AS package-builder

# Create a directory to hold the ubi9-micro filesystem
RUN mkdir -p /mnt/rootfs

# Copy the base filesystem from ubi9-micro into the builder
# Note: Using COPY --from directly in the RUN or copying via an intermediate stage
COPY --from=registry.access.redhat.com/ubi9/ubi-micro:latest / /mnt/rootfs

# Install git-core and tzdata into the /mnt/rootfs directory
RUN microdnf install \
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
    shadow-utils \
    openssh-clients \
    && \
    rm -rf /mnt/rootfs/var/cache/* /mnt/rootfs/var/log/* /mnt/rootfs/tmp/* \

####################################################################################################
# Final image
####################################################################################################
####################################################################################################
# Argo Rollouts Base - used as the base for both the release and dev argo rollouts images
####################################################################################################
FROM registry.access.redhat.com/ubi9/ubi-micro AS argo-rollouts-base

USER root

# Copy the modified root filesystem over the clean ubi9-micro base
COPY --from=package-builder /mnt/rootfs /

RUN groupadd -g 999 argo-rollouts && \
    useradd -l -r -u 999 -g argo-rollouts argo-rollouts && \
    mkdir -p /home/argo-rollouts && \
    chown argo-rollouts:0 /home/argo-rollouts && \
    chmod g=u /home/argo-rollouts && \
    rm -rf /tmp/* /var/tmp/*

# support for mounting configuration from a configmap
RUN mkdir -p /app/config/ssh && \
    touch /app/config/ssh/ssh_known_hosts && \
    ln -s /app/config/ssh/ssh_known_hosts /etc/ssh/ssh_known_hosts 

RUN mkdir -p /app/config/tls
RUN mkdir -p /app/config/gpg/source && \
    mkdir -p /app/config/gpg/keys && \
    chown argo-rollouts /app/config/gpg/keys && \
    chmod 0700 /app/config/gpg/keys
# Create directory for storing the binary for the default route plugin
RUN mkdir -p /plugins/rollouts-trafficrouter-openshift/

USER 999

WORKDIR /home/argo-rollouts

# Create the binary for the default route plugin to the plugins directory
COPY --from=rollouts-plugin-trafficrouter-openshift-build /go/src/github.com/argoproj/rollouts-plugin-trafficrouter-openshift/dist/rollouts-plugin-trafficrouter-openshift /plugins/rollouts-trafficrouter-openshift/openshift-route-plugin

COPY --from=argo-rollouts-build /go/src/github.com/argoproj/argo-rollouts/dist/rollouts-controller /usr/local/bin/
COPY --from=argo-rollouts-build /go/src/github.com/argoproj/git-lfs/bin/git-lfs /usr/local/bin/

LABEL \
    name="openshift-gitops-1/argo-rollouts-rhel9" \
    cpe="cpe:/a:redhat:openshift_gitops:1.24::el9" \
    License="Apache 2.0" \
    com.redhat.component="openshift-gitops-argo-rollouts-container" \
    com.redhat.delivery.appregistry="false" \
    upstream-vcs-type="git" \
    summary="Red Hat Openshift GitOps Argo Rollouts" \
    io.openshift.expose-services="" \
    io.openshift.tags="openshift,gitops,argorollouts" \
    io.k8s.display-name="openshift-gitops-argo-rollouts" \
    io.k8s.description="Red Hat Openshift GitOps Argo Rollouts" \
    maintainer="William Tam <wtam@redhat.com>" \
    description="Red Hat Openshift GitOps Argo Rollouts"

ENTRYPOINT [ "/usr/local/bin/rollouts-controller"]
