#!/usr/bin/env bash
# =============================================================================
# Automated run of the nine mandatory demonstration scenarios against the
# Docker Compose environment of the Python implementation.
#
#   docker compose up --build -d      # or let this script do it
#   tests/integration/run_all.sh
#
# Every request is sent from the client containers, so it genuinely traverses
# the proxy over the Docker network and arrives from a distinct client IP.
#
# The shipped config/proxy.yaml enforces the assignment's rate limit of three
# requests per minute per client IP. Functional scenarios therefore run
# against a generated copy with a higher ceiling (same routes, same upstreams,
# same everything else); the rate-limit scenario runs against the shipped file.
# Both variants are selected through PROXY_CONFIG_PATH, so no image rebuild is
# ever needed.
#
# Optional environment variables:
#   COMPOSE="docker compose"   command used for Compose
#   RATE_LIMIT_WAIT=65         seconds to wait for the window to roll over
#   EVIDENCE=path              where to write the evidence log
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

COMPOSE="${COMPOSE:-docker compose}"
if ! $COMPOSE version >/dev/null 2>&1; then
	if command -v docker-compose >/dev/null 2>&1; then
		COMPOSE="docker-compose"
	else
		echo "FATAL: neither 'docker compose' nor 'docker-compose' is available" >&2
		exit 1
	fi
fi

RATE_LIMIT_WAIT="${RATE_LIMIT_WAIT:-65}"
EVIDENCE="${EVIDENCE:-$ROOT/tests/expected/docker-run.txt}"
FUNCTIONAL_CONFIG_HOST="$ROOT/config/proxy.functional.yaml"
FUNCTIONAL_CONFIG_CONTAINER="/app/config/proxy.functional.yaml"
SHIPPED_CONFIG_CONTAINER="/app/config/proxy.yaml"

PASS=0
FAIL=0
mkdir -p "$(dirname "$EVIDENCE")"
: >"$EVIDENCE"

log() { printf '%s\n' "$*" | tee -a "$EVIDENCE"; }
pass() { PASS=$((PASS + 1)); log "PASS  $*"; }
fail() { FAIL=$((FAIL + 1)); log "FAIL  $*"; }
contains() { if [[ "$2" == *"$3"* ]]; then pass "$1"; else fail "$1 (expected '$3', got: $(printf '%s' "$2" | head -c 300))"; fi; }
is() { if [[ "$2" == "$3" ]]; then pass "$1"; else fail "$1 (got '$2', want '$3')"; fi; }
# The log volume persists across runs, so counts only ever grow: assert >= 1.
at_least_one() { # at_least_one <description> <count>
	local n="${2//[^0-9]/}"
	if [[ -n "$n" ]] && ((n >= 1)); then pass "$1"; else fail "$1 (log count: '${2:-none}')"; fi
}

c1() { $COMPOSE exec -T client1 "$@"; }
c2() { $COMPOSE exec -T client2 "$@"; }

# wait_ready <port>: a raw socket probe runs from the backend container, so it
# never consumes a client's rate-limit budget.
wait_ready() {
	local port="${1:-8080}" tries=60
	while ((tries-- > 0)); do
		if $COMPOSE exec -T backend python3 -c "import socket; s=socket.create_connection(('proxy', $port), 1); s.close()" >/dev/null 2>&1; then
			return 0
		fi
		sleep 0.5
	done
	return 1
}

use_config() { # use_config <container path> [http port]
	local port="${2:-8080}"
	log "  -> switching the proxy to $1 (HTTP port $port)"
	PROXY_CONFIG_PATH="$1" $COMPOSE up -d --force-recreate proxy >/dev/null 2>&1
	wait_ready "$port" || { fail "proxy did not become ready with $1 on port $port"; return 1; }
	return 0
}

make_functional_config() {
	python3 - "$ROOT/config/proxy.yaml" "$FUNCTIONAL_CONFIG_HOST" <<'PY'
import sys
src, dst = sys.argv[1], sys.argv[2]
text = open(src).read()
if "requests: 3\n" not in text:
    sys.exit("unexpected rate_limit block in the shipped configuration")
text = text.replace("requests: 3\n", "requests: 1000\n", 1)
open(dst, "w").write(text)
PY
}

# =============================================================================
log "=== BUILD AND START (docker compose up --build -d) ==="
make_functional_config || exit 1
if ! $COMPOSE up --build -d 2>&1 | tee -a "$EVIDENCE" | tail -5; then
	log "FATAL: docker compose up failed"
	exit 1
fi

log ""
log "=== docker compose ps ==="
$COMPOSE ps 2>&1 | tee -a "$EVIDENCE"

wait_ready 8080 || { log "FATAL: the proxy never opened its HTTP port"; exit 1; }
use_config "$FUNCTIONAL_CONFIG_CONTAINER" || exit 1

# =============================================================================
log ""
log "=== TEST 1: start up and configuration-driven listener port ==="
contains "myapp.ir/test is served through the proxy" "$(c1 curl -sS -m 10 http://myapp.ir:8080/test)" "FRONTEND: frontend1"

python3 - "$ROOT/config/proxy.yaml" "$ROOT/config/proxy.port8081.yaml" <<'PY'
import sys
src, dst = sys.argv[1], sys.argv[2]
text = open(src).read()
text = text.replace("requests: 3\n", "requests: 1000\n", 1)
assert 'port: 8080' in text
text = text.replace("port: 8080", "port: 8081", 1)
open(dst, "w").write(text)
PY
if use_config "/app/config/proxy.port8081.yaml" 8081; then
	contains "after changing listeners.http.port to 8081 and restarting, the new port serves traffic (no rebuild)" \
		"$(c1 curl -sS -m 10 http://myapp.ir:8081/test)" "FRONTEND: frontend1"
	is "the old port is no longer served" \
		"$(c1 curl -s -o /dev/null -w '%{http_code}' -m 3 http://myapp.ir:8080/test || true)" "000"
fi
use_config "$FUNCTIONAL_CONFIG_CONTAINER" || exit 1
rm -f "$ROOT/config/proxy.port8081.yaml"

# =============================================================================
log ""
log "=== TEST 2: domain based and path based routing (from the client containers) ==="
contains "myapp.ir/test -> frontend1" "$(c1 curl -sS -m 10 http://myapp.ir:8080/test)" "FRONTEND: frontend1"
contains "meow.ir/test  -> frontend2" "$(c2 curl -sS -m 10 http://meow.ir:8080/test)" "FRONTEND: frontend2"
contains "myapp.ir/website -> frontend1" "$(c1 curl -sS -m 10 http://myapp.ir:8080/website)" "FRONTEND: frontend1"
contains "myapp.ir/meow    -> frontend2" "$(c1 curl -sS -m 10 http://myapp.ir:8080/meow)" "FRONTEND: frontend2"
is "unknown path returns 404" "$(c1 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/nope)" "404"

# =============================================================================
log ""
log "=== TEST 3: POST request body and response forwarding ==="
POST="$(c1 curl -sS -m 10 -X POST -H 'Content-Type: text/plain' --data-binary 'reverse-proxy-test-body' http://myapp.ir:8080/api/test)"
contains "frontend received the complete 23-byte body" "$POST" '"received_bytes": 23'
contains "shared backend received the same body" "$POST" '"body": "reverse-proxy-test-body"'
contains "frontend2 reaches the shared backend" \
	"$(c2 curl -sS -m 10 http://meow.ir:8080/backend-info)" '"service": "shared-backend"'
is "4 MiB streamed response arrives completely" \
	"$(c1 curl -sS -m 30 http://myapp.ir:8080/stream/large | wc -c | tr -d ' ')" "4194304"

# =============================================================================
log ""
log "=== TEST 4: connection-specific headers (RFC 9110 section 7.6.1) ==="
HDR="$(c1 curl -sS -m 10 -H 'Connection: X-Test' -H 'X-Test: request' http://myapp.ir:8080/headers)"
contains "X-Test was removed before reaching the frontend" "$HDR" '"x_test_present": false'
contains "Connection was removed before reaching the frontend" "$HDR" '"connection_present": false'
contains "X-Forwarded-For carries the client container IP" "$HDR" '"X-Forwarded-For": ['
RESP_HEADERS="$(c1 curl -sS -m 10 -D - -o /dev/null http://myapp.ir:8080/headers/hop)"
if [[ "$RESP_HEADERS" != *"X-Test"* ]]; then pass "response X-Test was stripped"; else fail "response X-Test leaked"; fi
if [[ "$RESP_HEADERS" != *"Connection: X-Test"* ]]; then pass "response Connection: X-Test was stripped"; else fail "response Connection leaked"; fi
contains "ordinary response header was preserved" "$RESP_HEADERS" "X-Keep-Me: still-here"

# =============================================================================
log ""
log "=== TEST 5: round-robin load balancing ==="
$COMPOSE restart proxy >/dev/null 2>&1
wait_ready 8080 || { log "FATAL: proxy did not restart"; exit 1; }
LB_SEQ=""
for _ in 1 2 3 4; do
	BODY="$(c1 curl -sS -m 10 http://myapp.ir:8080/lb)"
	case "$BODY" in
	*"FRONTEND: frontend1"*) LB_SEQ+="1" ;;
	*"FRONTEND: frontend2"*) LB_SEQ+="2" ;;
	*) LB_SEQ+="?" ;;
	esac
done
is "four consecutive requests alternate 1,2,1,2" "$LB_SEQ" "1212"

# =============================================================================
log ""
log "=== TEST 6: per-client-IP fixed-window rate limiting (shipped 3/min) ==="
use_config "$SHIPPED_CONFIG_CONTAINER" || exit 1
CODES=""
for _ in 1 2 3 4; do
	CODES+="$(c1 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/rl),"
done
is "client1: three requests succeed then the fourth is 429" "$CODES" "200,200,200,429,"
is "client2 has an independent allowance" \
	"$(c2 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/rl)" "200"
if [[ "$RATE_LIMIT_WAIT" -gt 0 ]]; then
	log "  waiting ${RATE_LIMIT_WAIT}s for the fixed window to expire ..."
	sleep "$RATE_LIMIT_WAIT"
	is "client1 is allowed again after the window expires" \
		"$(c1 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/rl)" "200"
fi
use_config "$FUNCTIONAL_CONFIG_CONTAINER" || exit 1

# =============================================================================
log ""
log "=== TEST 7: SSH forwarding through the raw TCP tunnel, concurrent with HTTP ==="
SSH_HOST="$(c1 ssh -p 2222 -o BatchMode=yes -o ConnectTimeout=5 tunnel@proxy hostname 2>&1)"
contains "ssh through the proxy reaches the sshd backend hostname" "$SSH_HOST" "ssh-backend"
c1 sh -c 'ssh -p 2222 -o BatchMode=yes -o ConnectTimeout=5 tunnel@proxy "sleep 3; hostname" > /tmp/ssh-session.out 2>&1 &' >/dev/null 2>&1
sleep 0.8
contains "HTTP is still answered while the SSH session is open" \
	"$(c2 curl -sS -m 10 http://myapp.ir:8080/test)" "FRONTEND: frontend1"
sleep 3
contains "the SSH session finished successfully after the HTTP request" \
	"$(c1 cat /tmp/ssh-session.out)" "ssh-backend"

# =============================================================================
log ""
log "=== TEST 8: backend failure isolation and HTTP 502 ==="
is "route is healthy before the failure" "$(c1 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/fail)" "200"
$COMPOSE stop frontend1 >/dev/null 2>&1
sleep 0.5
is "stopped frontend1 -> 502 Bad Gateway" "$(c1 curl -s -o /dev/null -w '%{http_code}' -m 10 http://myapp.ir:8080/fail)" "502"
contains "the other frontend still answers" "$(c2 curl -sS -m 10 http://meow.ir:8080/test)" "FRONTEND: frontend2"
$COMPOSE start frontend1 >/dev/null 2>&1
sleep 1

# =============================================================================
log ""
log "=== TEST 9: persistent logs and request correlation ==="
TRACE_HEADERS="$(c1 curl -sS -m 10 -D - -o /dev/null http://myapp.ir:8080/test)"
REQ_ID="$(printf '%s' "$TRACE_HEADERS" | tr -d '\r' | sed -n 's/^[Xx]-[Rr]equest-[Ii]d: *//p' | head -1)"
if [[ -z "$REQ_ID" ]]; then
	fail "response did not carry X-Request-Id"
else
	pass "response carried request id $REQ_ID"
	TRACE="$($COMPOSE exec -T proxy grep "request_id=$REQ_ID" /app/logs/proxy.log 2>&1)"
	for event in request_received route_selected upstream_selected forwarded response_received completed; do
		contains "log contains event=$event" "$TRACE" "event=$event"
	done
	log "--- complete trace from /app/logs/proxy.log ---"
	log "$TRACE"
fi
at_least_one "rate limiting is logged" "$($COMPOSE exec -T proxy grep -c 'event=rate_limited' /app/logs/proxy.log 2>/dev/null)"
at_least_one "backend failure is logged" "$($COMPOSE exec -T proxy grep -c 'event=forward_failed' /app/logs/proxy.log 2>/dev/null)"
at_least_one "successful requests are logged" "$($COMPOSE exec -T proxy grep -c 'event=completed' /app/logs/proxy.log 2>/dev/null)"
at_least_one "SSH tunnel connections are logged" "$($COMPOSE exec -T proxy grep -c 'event=tunnel_open' /app/logs/proxy.log 2>/dev/null)"

rm -f "$FUNCTIONAL_CONFIG_HOST"

# =============================================================================
log ""
log "=== SUMMARY ==="
log "passed: $PASS   failed: $FAIL"
log "evidence: $EVIDENCE"
[[ "$FAIL" -eq 0 ]] || exit 1
exit 0
