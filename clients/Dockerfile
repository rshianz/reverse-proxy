# =============================================================================
# Client container image, used by both client1 and client2.
#
# It is a toolbox container: the reviewer (or the test scripts) exec into it
# and send HTTP requests / open SSH sessions through the reverse proxy, so the
# traffic genuinely originates from a distinct client IP.
# =============================================================================
FROM alpine:3.21

RUN apk add --no-cache bash curl openssh-client jq ca-certificates \
    && mkdir -p /root/.ssh \
    && chmod 700 /root/.ssh \
    && printf 'Host *\n    StrictHostKeyChecking no\n    UserKnownHostsFile /dev/null\n    LogLevel ERROR\n' > /root/.ssh/config \
    && chmod 600 /root/.ssh/config

WORKDIR /root
CMD ["sleep", "infinity"]
