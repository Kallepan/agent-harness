FROM debian:bookworm-slim AS egress

RUN apt-get update && apt-get install -y --no-install-recommends squid \
    && rm -rf /var/lib/apt/lists/*
COPY squid.conf /etc/squid/squid.conf
USER proxy
ENTRYPOINT ["squid", "-N", "-f", "/etc/squid/squid.conf"]

FROM debian:bookworm-slim AS gateway

RUN apt-get update && apt-get install -y --no-install-recommends nginx-light \
    && rm -rf /var/lib/apt/lists/*
COPY nginx.conf /etc/nginx/nginx.conf
COPY --chmod=755 gateway.sh /usr/local/bin/browser-gateway
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/browser-gateway"]

FROM node:24.14.0-bookworm-slim AS desktop

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    DISPLAY=:99
WORKDIR /opt/browser
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl fonts-liberation novnc openbox tigervnc-standalone-server websockify x11-utils \
    && npm install --omit=dev --no-audit --no-fund @playwright/mcp@0.0.86 \
    && ./node_modules/.bin/playwright install --with-deps --no-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 desktop.sh /usr/local/bin/browser-desktop
USER node
WORKDIR /home/node
ENTRYPOINT ["/usr/local/bin/browser-desktop"]
