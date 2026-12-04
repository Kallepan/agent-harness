FROM debian:bookworm-slim

ARG AGENT_UID=1000
ARG AGENT_GID=1000

ENV DEBIAN_FRONTEND=noninteractive \
    HOME=/home/agent \
    USER=agent \
    NIX_CONF_DIR=/etc/nix \
    DEVBOX_NO_PROMPT=true \
    NPM_CONFIG_PREFIX=/home/agent/.npm-global \
    PATH="/home/agent/.opencode/bin:/home/agent/.npm-global/bin:/home/agent/.nix-profile/bin:/nix/var/nix/profiles/default/bin:/usr/local/bin:${PATH}"

# Install minimal runtime dependencies required by Nix, Devbox, Git/SSH, and OpenCode
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    less \
    openssh-client \
    tini \
    unzip \
    xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Create non-root agent user and required mount/state directories
RUN groupadd --gid "${AGENT_GID}" agent \
    && useradd --uid "${AGENT_UID}" --gid "${AGENT_GID}" --create-home --home-dir /home/agent --shell /bin/bash agent \
    && mkdir -p \
        /nix \
        /etc/nix \
        /workspace \
        /home/agent/scripts \
        /home/agent/.config/opencode \
        /home/agent/.local/share/opencode \
        /home/agent/.local/state/opencode \
        /home/agent/.cache/uv \
        /home/agent/.npm-global \
        /home/agent/.opencode/bin \
        /home/agent/.secrets \
        /home/agent/.kube \
        /home/agent/.talos \
        /home/agent/.ssh \
    && chown -R agent:agent /nix /workspace /home/agent

# Configure Nix for single-user container builds with faster parallel downloads
RUN printf '%s\n' \
    'experimental-features = nix-command flakes' \
    'sandbox = false' \
    'filter-syscalls = false' \
    'max-jobs = auto' \
    'http-connections = 50' \
    > /etc/nix/nix.conf

# Install Devbox binary system-wide and ensure non-root users can execute it
RUN curl -fsSL https://get.jetify.com/devbox | FORCE=1 bash \
    && chmod 0755 /usr/local/bin/devbox && \
    devbox version update

USER agent

# Install single-user Nix as the non-root agent user
RUN curl -fsSL https://nixos.org/nix/install | sh -s -- --no-daemon

# Pre-initialize the Devbox environment in the agent's home directory
COPY --chown=agent:agent devbox.json devbox.lock /home/agent/
WORKDIR /home/agent
RUN devbox install

# Install OpenCode via the official v2 installer
ARG OPENCODE_VERSION
RUN test -n "${OPENCODE_VERSION}" \
    && (curl -fsSL https://opencode.ai/v2/install | bash -s -- --version "${OPENCODE_VERSION}" --no-modify-path) \
    && devbox run --config /home/agent -- opencode --version

# Install any custom CA certificates from ./certs (*.crt / *.pem) into the system trust store.
# Placed after Devbox + OpenCode installs to preserve Docker build cache.
USER root
COPY certs/ /tmp/custom-certs/
RUN set -eu; \
    installed=0; \
    for f in /tmp/custom-certs/*.pem /tmp/custom-certs/*.crt; do \
        [ -f "$f" ] || continue; \
        base="$(basename "$f")"; \
        name="${base%.pem}"; \
        name="${name%.crt}"; \
        install -m 0644 "$f" "/usr/local/share/ca-certificates/${name}.crt"; \
        installed=1; \
    done; \
    rm -rf /tmp/custom-certs; \
    if [ "$installed" -eq 1 ]; then update-ca-certificates; fi
USER agent

ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt \
    CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt

WORKDIR /workspace

ENTRYPOINT ["/usr/bin/tini", "--", "devbox", "run", "--config", "/home/agent", "--", "opencode"]
