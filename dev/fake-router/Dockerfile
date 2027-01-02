# Test double for an Asus router: BusyBox + Dropbear + fake `nvram` and `wl`.
# Used by dev/docker-compose.dev.yml to test the stack without real hardware, and by .preview/compose.yaml.
# Pinned by digest (Dependabot's docker ecosystem keeps it current); the tag is for readers.
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
# Runs as uid 10001 (the collector image's user) in group 0: Dropbear listens on unprivileged port 2222 and
# accepts key logins for `router`, /keys is owned by 10001 so the preview's throwaway key needs no chown, and
# group 0 lets BusyBox `ping` use unprivileged ICMP sockets on both Docker and Podman.
RUN apk add --no-cache dropbear openssh-keygen \
 && adduser -D -u 10001 -G root router \
 && sed -i 's/^router:[^:]*:/router:*:/' /etc/shadow \
 && mkdir -p /etc/dropbear /etc/fake-router /var/lib/misc /keys /home/router/.ssh \
 && chown router:root /etc/dropbear /etc/fake-router /var/lib/misc /keys /home/router /home/router/.ssh \
 && chmod 755 /home/router /etc/fake-router /var/lib/misc \
 && chmod 700 /etc/dropbear /keys /home/router/.ssh
COPY nvram wl /usr/bin/
# Used when FAKE_NETWORK=1 (entrypoint.sh writes /etc/fake-router/wan).
COPY ping traceroute /usr/local/share/fake-router/
COPY entrypoint.sh /entrypoint.sh
RUN chmod 755 /usr/bin/nvram /usr/bin/wl /usr/local/share/fake-router/* /entrypoint.sh \
 && for tool in ping traceroute; do \
      path="$(command -v "$tool")"; \
      printf '#!/bin/sh\nif [ -r /etc/fake-router/wan ]; then exec /usr/local/share/fake-router/%s "$@"; fi\nexec /bin/busybox %s "$@"\n' "$tool" "$tool" > "$path.wrap"; \
      chmod 755 "$path.wrap"; \
      mv "$path.wrap" "$path"; \
    done
USER 10001:0
EXPOSE 2222
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
  CMD test -s /home/router/.ssh/authorized_keys && pidof dropbear || exit 1
ENTRYPOINT ["/entrypoint.sh"]
