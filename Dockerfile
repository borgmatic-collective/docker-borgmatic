# syntax = docker/dockerfile:latest

ARG ALPINE_VERSION=3.25
ARG PYTHON_VERSION=3.15
ARG UV_VERSION=0.13.15

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM python:${PYTHON_VERSION}-alpine${ALPINE_VERSION} AS base
ARG TARGETARCH

LABEL maintainer='borgmatic-collective'

# SHA-256 of the s6-overlay tarballs for S6_OVERLAY_VERSION (below). Verified by
# `ADD --checksum`. Regenerate with scripts/update-s6-checksums.sh after a bump;
# CI (scripts/check-s6-checksums.sh) fails if they no longer match the release.
FROM base AS base-amd64
ENV S6_OVERLAY_ARCH=x86_64 \
    S6_OVERLAY_ARCH_SHA256=e6befcc96a437a3831386ecfc51808c5d3e939dc5fe3c02ae9284599e8aa2408 \
    S6_OVERLAY_SYMLINKS_ARCH_SHA256=6251226709efc0c88800a8c140404d93b391e1b4051ef50fa0e8aac1fdcf738c

FROM base AS base-arm64
ENV S6_OVERLAY_ARCH=aarch64 \
    S6_OVERLAY_ARCH_SHA256=b17f17a82e7a515c682a91edaf2ffdabb73f891981b6c1fd712115693a2f8b4c \
    S6_OVERLAY_SYMLINKS_ARCH_SHA256=6251226709efc0c88800a8c140404d93b391e1b4051ef50fa0e8aac1fdcf738c

# hadolint ignore=DL3006
FROM base-${TARGETARCH}

# Build args are not inherited between stages: redeclare what this stage uses.
ARG TARGETARCH
ARG S6_OVERLAY_VERSION=3.2.3.2
ARG S6_OVERLAY_NOARCH_SHA256=5379750ed30a84bbd2e2dd74847ba6b5bd29cd0b2e3ea2ec58049b57eb2eda12
ARG S6_OVERLAY_SYMLINKS_NOARCH_SHA256=a215675c375aca9efecde3065df22b19fb8dcdc1362566931c6b5e778099a0fb
ARG REVISION=unknown

LABEL org.opencontainers.image.title="borgmatic-docker" \
      org.opencontainers.image.description="Borgmatic, Borg and Apprise on Alpine with the S6 overlay" \
      org.opencontainers.image.source="https://github.com/borgmatic-collective/docker-borgmatic" \
      org.opencontainers.image.licenses="GPL-3.0-only" \
      org.opencontainers.image.revision="${REVISION}"

ENV LANG='en_US.UTF-8'                      \
    LANGUAGE='en_US.UTF-8'                  \
    S6_LOGGING="1"                          \
    S6_VERBOSITY="0"                        \
    S6_CMD_WAIT_FOR_SERVICES="1"             \
    S6_CMD_WAIT_FOR_SERVICES_MAXTIME="0"     \
    S6_CMD_ARG0="/command/with-contenv"     \
    TZ="Europe/London"

# Install system packages first — this layer is independent of S6 and borgmatic
# versions, so it stays cached across S6 bumps and requirements.txt changes.
# hadolint ignore=DL3005,DL3018,DL3019,DL3059
RUN --mount=type=cache,id=apk-${TARGETARCH},target=/etc/apk/cache \
    apk upgrade -U && \
    apk add -U          \
        bash            \
        bash-completion \
        btrfs-progs     \
        ca-certificates \
        curl            \
        findmnt         \
        fuse            \
        acl-libs        \
        libxxhash       \
        lz4-libs        \
        mariadb-client      \
        mariadb-connector-c \
        mongodb-tools       \
        openssh-client      \
        openssl             \
        postgresql-client   \
        sshfs               \
        sqlite              \
        tzdata              \
        xxhash

# hadolint ignore=DL3059
# Add S6 Overlay — separate layer so S6 bumps don't invalidate the apk layer
ADD --checksum=sha256:${S6_OVERLAY_ARCH_SHA256} https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-${S6_OVERLAY_ARCH}.tar.xz /tmp/s6-overlay.tar.xz
ADD --checksum=sha256:${S6_OVERLAY_NOARCH_SHA256} https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-noarch.tar.xz /tmp
ADD --checksum=sha256:${S6_OVERLAY_SYMLINKS_NOARCH_SHA256} https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-symlinks-noarch.tar.xz /tmp
ADD --checksum=sha256:${S6_OVERLAY_SYMLINKS_ARCH_SHA256} https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-symlinks-arch.tar.xz /tmp

# hadolint ignore=DL3059
RUN <<EOF
    set -xe
    tar -C / -Jxpf /tmp/s6-overlay.tar.xz
    tar -C / -Jxpf /tmp/s6-overlay-noarch.tar.xz
    tar -C / -Jxpf /tmp/s6-overlay-symlinks-noarch.tar.xz
    tar -C / -Jxpf /tmp/s6-overlay-symlinks-arch.tar.xz
    rm -rf /tmp/*.tar.xz
EOF

COPY --link requirements.txt /

# hadolint ignore=DL3013,DL3018,DL3042
RUN --mount=type=cache,id=uv,target=/root/.cache/uv,sharing=locked \
    --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    <<EOF
    set -xe
    export UV_INDEX_STRATEGY=unsafe-best-match UV_LINK_MODE=copy
    uv pip install --system --require-hashes --compile-bytecode -r requirements.txt
    apk add --no-cache -U borgmatic-bash-completion
    mv /usr/local/bin/borgmatic /usr/local/bin/borgmatic.bin
EOF

COPY --chmod=744 --link root/ /

VOLUME /root/.local/state/borgmatic
VOLUME /root/.config/borg
VOLUME /root/.cache/borg

# Healthy while crond runs and no SSH host key problem is recorded;
# HEALTHCHECK_MAX_AGE adds a last-success age limit.
# The long start period covers package installs at startup.
HEALTHCHECK --interval=60s --timeout=10s --start-period=5m --retries=3 \
    CMD [ "/usr/local/bin/healthcheck" ]

ENTRYPOINT [ "/init" ]
