# Test double for an Asus router: BusyBox + Dropbear + fake `nvram` and `wl`.
# Used by dev/docker-compose.dev.yml to test the stack without real hardware, and by .preview/compose.yaml.
FROM alpine:3.25
# Like a real Asus, the SSH login is uid 0 and nvram/wl are on the default PATH.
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
