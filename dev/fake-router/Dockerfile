# Test double for an Asus router: BusyBox + Dropbear + fake `nvram` and `wl`.
# Used by dev/docker-compose.dev.yml to test the stack without real hardware, and by .preview/compose.yaml.
# Pinned by digest (Dependabot's docker ecosystem keeps it current); the tag is for readers.
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
# Like a real Asus, the SSH login is uid 0 and nvram/wl are on the default PATH. So this test double runs as root
# on purpose (no USER): dropbear listens on 22, logs in root, and the entrypoint swaps /bin/ping and hands the
# throwaway key to the collector's uid. It holds no data and has no access to anything real.
RUN apk add --no-cache dropbear openssh-keygen \
 && sed -i 's/^root:[^:]*:/root:*:/' /etc/shadow \
 && mkdir -p /etc/dropbear /var/lib/misc
COPY nvram wl /usr/bin/
# Swapped in for the real ones by FAKE_NETWORK=1 (see entrypoint.sh).
COPY ping traceroute /usr/local/share/fake-router/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /usr/bin/nvram /usr/bin/wl /usr/local/share/fake-router/* /entrypoint.sh
EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
