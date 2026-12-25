# =============================================================================
# SSH destination server (ssh-server).
#
# Runs a real sshd so the raw TCP tunnel is exercised with the actual SSH
# protocol. Credentials are throwaway test credentials and are documented in
# the README; no personal key material is used.
# =============================================================================
FROM alpine:3.21

RUN apk add --no-cache openssh \
    && adduser -D -s /bin/sh tunnel \
    && echo 'tunnel:phase1pass' | chpasswd \
    && mkdir -p /home/tunnel/.ssh \
    && chmod 700 /home/tunnel/.ssh \
    && ssh-keygen -A

COPY sshd_config /etc/ssh/sshd_config
COPY keys/id_ed25519.pub /home/tunnel/.ssh/authorized_keys

RUN chown -R tunnel:tunnel /home/tunnel/.ssh \
    && chmod 600 /home/tunnel/.ssh/authorized_keys

EXPOSE 22
CMD ["/usr/sbin/sshd", "-D", "-e"]
