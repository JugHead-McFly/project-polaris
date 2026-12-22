FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
RUN PORT=10000 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
