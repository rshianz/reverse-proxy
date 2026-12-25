#!/usr/bin/env bash
# =============================================================================
# Native (non-Docker) end-to-end verification of the nine required scenarios.
#
# The primary deployment is Docker Compose (see README.md). This script runs
# the very same Python programs on loopback ports so the behaviour can be
# verified on a host that has Python 3 but no Docker daemon:
#
#   * proxy       127.0.0.1:18080 (HTTP) / 127.0.0.1:12222 (raw TCP listener)
#   * frontend1   127.0.0.1:8101
#   * frontend2   127.0.0.1:8102
#   * backend     127.0.0.1:9000
#   * TCP target  127.0.0.1:12223 served by socat (byte-exact echo). A real
#                 sshd cannot run without root, so the tunnel is verified with
#                 an echo service here; the Docker environment uses real sshd.
#
# Domain names are simulated with `curl --resolve`, which is the native
# equivalent of the Docker network aliases (myapp.ir / meow.ir).
#
# Two configurations are derived from the shipped config/proxy.yaml:
#   * functional variant - same routes/upstreams, higher rate-limit ceiling, so
#     the routing / forwarding / balancing scenarios are not throttled;
#   * shipped variant    - the assignment's 3 requests per 1 minute, used by
#     the rate-limit scenario.
#
# Usage:
#   tests/integration/local_verify.sh
#   RATE_LIMIT_WAIT=0 tests/integration/local_verify.sh   # skip the 65s wait
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d /tmp/proxy-py-verify.XXXXXX)"
EVIDENCE="$ROOT/tests/expected/local-run.txt"
HTTP_PORT=18080
ALT_HTTP_PORT=18081
SSH_PORT=12222        # the proxy's raw TCP listener
TCP_TARGET_PORT=12223 # stands in for the sshd destination
RATE_LIMIT_WAIT="${RATE_LIMIT_WAIT:-65}"
PYTHON="${PYTHON:-python3}"

PASS=0
FAIL=0
PROXY_PID=""
BACKEND_PID=""
FRONTEND1_PID=""
FRONTEND2_PID=""
SOCAT_PID=""

mkdir -p "$(dirname "$EVIDENCE")"
: >"$EVIDENCE"

log() { printf '%s\n' "$*" | tee -a "$EVIDENCE"; }
pass() { PASS=$((PASS + 1)); log "PASS  $*"; }
fail() { FAIL=$((FAIL + 1)); log "FAIL  $*"; }
warn() { log "WARN  $*"; }

contains() { # desc haystack needle
	if [[ "$2" == *"$3"* ]]; then pass "$1"; else fail "$1 (expected to contain: $3)"; fi
}
not_contains() { # desc haystack needle
	if [[ "$2" != *"$3"* ]]; then pass "$1"; else fail "$1 (unexpectedly contains: $3)"; fi
}
is() { # desc got want
	if [[ "$2" == "$3" ]]; then pass "$1"; else fail "$1 (got '$2', want '$3')"; fi
}
json_is() { # desc json python-expression
	local desc="$1" body="$2" expr="$3"
	if printf '%s' "$body" | "$PYTHON" -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($expr) else 1)" 2>/dev/null; then
		pass "$desc"
	else
		fail "$desc (json predicate failed: $expr) body: $(printf '%s' "$body" | head -c 400)"
	fi
}

cleanup() {
	for pid in "$PROXY_PID" "$BACKEND_PID" "$FRONTEND1_PID" "$FRONTEND2_PID" "$SOCAT_PID"; do
		[[ -n "$pid" ]] && kill "$pid" 2>/dev/null
	done
	sleep 0.3
	for pid in "$PROXY_PID" "$BACKEND_PID" "$FRONTEND1_PID" "$FRONTEND2_PID" "$SOCAT_PID"; do
		[[ -n "$pid" ]] && kill -9 "$pid" 2>/dev/null
	done
}
trap cleanup EXIT

# --------------------------------------------------------------- build ------
log "=== CHECK ==="
"$PYTHON" --version | tee -a "$EVIDENCE"
if ! "$PYTHON" -c "import yaml" 2>/dev/null; then
	log "FATAL: PyYAML is not installed. Run: pip install -r proxy/requirements.txt"
	exit 1
fi
"$PYTHON" -c "import yaml; print('PyYAML', yaml.__version__)" | tee -a "$EVIDENCE"
log "no build step: the proxy and the services are plain Python 3 programs (standard library + PyYAML)"

# ------------------------------------------------- derived configurations ---
# make_config <requests> <output>: the shipped config with loopback addresses,
# the given rate-limit ceiling and a temporary log file.
make_config() {
	local requests="$1" out="$2" logfile="$TMP/proxy.log"
	"$PYTHON" - "$ROOT/config/proxy.yaml" "$out" "$logfile" "$requests" <<'PY'
import re, sys
src, dst, logfile, requests = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
text = open(src).read()
text = text.replace('http:\n    address: "0.0.0.0"\n    port: 8080',
                    'http:\n    address: "127.0.0.1"\n    port: 18080')
text = text.replace('ssh:\n    address: "0.0.0.0"\n    port: 2222',
                    'ssh:\n    address: "127.0.0.1"\n    port: 12222')
text = re.sub(r'address: "frontend1"\s*\n\s*port: 80', 'address: "127.0.0.1"\n        port: 8101', text)
text = re.sub(r'address: "frontend2"\s*\n\s*port: 80', 'address: "127.0.0.1"\n        port: 8102', text)
text = re.sub(r'address: "ssh-server"\s*\n\s*port: 22', 'address: "127.0.0.1"\n    port: 12223', text)
text = text.replace('file: "/app/logs/proxy.log"', 'file: "%s"' % logfile)
text = text.replace('requests: 3\n', 'requests: %s\n' % requests, 1)
open(dst, "w").write(text)
PY
}
FUNCTIONAL_CONFIG="$TMP/proxy.functional.yaml"
SHIPPED_CONFIG="$TMP/proxy.shipped.yaml"
make_config 1000 "$FUNCTIONAL_CONFIG"
make_config 3 "$SHIPPED_CONFIG"
CONFIG="$FUNCTIONAL_CONFIG"

# ------------------------------------------------------------- services -----
log ""
log "=== SERVICES ==="
PORT=9000 "$PYTHON" "$ROOT/backend/main.py" >>"$TMP/backend.log" 2>&1 &
BACKEND_PID=$!
FRONTEND_NAME=frontend1 BACKEND_URL=http://127.0.0.1:9000 PORT=8101 "$PYTHON" "$ROOT/frontends/frontend/frontend.py" >>"$TMP/frontend1.log" 2>&1 &
FRONTEND1_PID=$!
FRONTEND_NAME=frontend2 BACKEND_URL=http://127.0.0.1:9000 PORT=8102 "$PYTHON" "$ROOT/frontends/frontend/frontend.py" >>"$TMP/frontend2.log" 2>&1 &
FRONTEND2_PID=$!
if command -v socat >/dev/null 2>&1; then
	socat TCP-LISTEN:$TCP_TARGET_PORT,reuseaddr,fork EXEC:/bin/cat >>"$TMP/socat.log" 2>&1 &
	SOCAT_PID=$!
else
	warn "socat is not installed: the raw TCP tunnel scenario will be skipped"
fi

wait_for_port() { # wait_for_port host port
	local tries=100
	while ((tries-- > 0)); do
		if (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null; then exec 3>&-; return 0; fi
		sleep 0.1
	done
	return 1
}

start_proxy() { # start_proxy <config>
	local cfg="${1:-$CONFIG}"
	"$PYTHON" "$ROOT/proxy/main.py" -config "$cfg" >>"$TMP/proxy.stderr" 2>&1 &
	PROXY_PID=$!
	local tries=100
	while ((tries-- > 0)); do
		# A raw socket probe from another loopback IP never consumes the
		# rate-limit budget of the client IP used by the scenarios.
		if "$PYTHON" -c "import socket; s=socket.create_connection(('127.0.0.1', 18080), 0.2); s.close()" 2>/dev/null; then
			return 0
		fi
		sleep 0.1
	done
	log "FATAL: proxy did not become ready; last stderr lines:"
	tail -5 "$TMP/proxy.stderr" | tee -a "$EVIDENCE"
	return 1
}

stop_proxy() {
	[[ -z "$PROXY_PID" ]] && return 0
	kill "$PROXY_PID" 2>/dev/null
	for _ in $(seq 1 50); do
		kill -0 "$PROXY_PID" 2>/dev/null || break
		sleep 0.1
	done
	kill -9 "$PROXY_PID" 2>/dev/null
	wait "$PROXY_PID" 2>/dev/null
	PROXY_PID=""
}

wait_for_port 127.0.0.1 9000 || { log "FATAL: backend did not start"; exit 1; }
wait_for_port 127.0.0.1 8101 || { log "FATAL: frontend1 did not start"; exit 1; }
wait_for_port 127.0.0.1 8102 || { log "FATAL: frontend2 did not start"; exit 1; }
start_proxy "$CONFIG" || exit 1
log "services ready (proxy config: $CONFIG)"
log "derived functional config keeps routes/upstreams and raises rate_limit.requests to 1000;"
log "the rate-limit scenario switches back to the shipped 3 requests / 1m configuration."

http() { # http <host> <port> <path> [curl args...]
	local host="$1" port="$2" path="$3"
	shift 3
	curl -sS -m 15 --resolve "$host:$port:127.0.0.1" "$@" "http://$host:$port$path"
}
status_of() { # status_of <host> <path> [curl args...]
	local host="$1" path="$2"
	shift 2
	curl -s -o /dev/null -w '%{http_code}' -m 15 --resolve "$host:$HTTP_PORT:127.0.0.1" "$@" "http://$host:$HTTP_PORT$path"
}

# =============================================================================
log ""
log "=== TEST 1: start up, configuration file, listener port reload ==="
FRONT1="$(http myapp.ir "$HTTP_PORT" /test)"
contains "the proxy reads its configuration and serves myapp.ir/test from frontend1" "$FRONT1" "FRONTEND: frontend1"

"$PYTHON" - "$CONFIG" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read().replace('    port: 18080', '    port: 18081', 1)
assert 'port: 18081' in t
open(p, 'w').write(t)
PY
stop_proxy
HTTP_PORT=$ALT_HTTP_PORT
if "$PYTHON" "$ROOT/proxy/main.py" -config "$CONFIG" >>"$TMP/proxy.stderr" 2>&1 &
then
	PROXY_PID=$!
	READY=0
	for _ in $(seq 1 100); do
		if "$PYTHON" -c "import socket; s=socket.create_connection(('127.0.0.1', 18081), 0.2); s.close()" 2>/dev/null; then READY=1; break; fi
		sleep 0.1
	done
	if [[ "$READY" == "1" ]]; then
		RELOADED="$(http myapp.ir "$ALT_HTTP_PORT" /test)"
		contains "after editing listeners.http.port and restarting, port 18081 serves traffic (no rebuild)" "$RELOADED" "FRONTEND: frontend1"
		is "the old port 18080 is no longer served" "$(curl -s -o /dev/null -w '%{http_code}' -m 2 --resolve "myapp.ir:18080:127.0.0.1" http://myapp.ir:18080/test || true)" "000"
	else
		fail "the proxy did not open the reconfigured port 18081"
	fi
else
	fail "the proxy did not start on the reconfigured port"
fi
stop_proxy
make_config 1000 "$FUNCTIONAL_CONFIG"
HTTP_PORT=18080
start_proxy "$FUNCTIONAL_CONFIG" || exit 1

# =============================================================================
log ""
log "=== TEST 2: domain based and path based routing ==="
contains "myapp.ir/test -> frontend1" "$(http myapp.ir "$HTTP_PORT" /test)" "FRONTEND: frontend1"
contains "meow.ir/test  -> frontend2 (same path, different domain)" "$(http meow.ir "$HTTP_PORT" /test)" "FRONTEND: frontend2"
contains "myapp.ir/website -> frontend1" "$(http myapp.ir "$HTTP_PORT" /website)" "FRONTEND: frontend1"
contains "myapp.ir/meow    -> frontend2 (same domain, different path)" "$(http myapp.ir "$HTTP_PORT" /meow)" "FRONTEND: frontend2"
is "unknown path returns 404" "$(status_of myapp.ir /does-not-exist)" "404"
is "unknown domain returns 404" "$(status_of unknown.example /test)" "404"

# Two requests on one TCP connection (HTTP/1.1 persistent connection).
PERSISTENT="$(curl -sS -m 15 --resolve "myapp.ir:$HTTP_PORT:127.0.0.1" \
	"http://myapp.ir:$HTTP_PORT/test" "http://myapp.ir:$HTTP_PORT/website" | grep -c 'FRONTEND: frontend1')"
is "two requests on one persistent TCP connection both succeeded" "$PERSISTENT" "2"

# =============================================================================
log ""
log "=== TEST 3: HTTP request/response forwarding, POST body, streaming ==="
POST_BODY="reverse-proxy-test-body"
POST_RESP="$(http myapp.ir "$HTTP_PORT" /api/test -X POST -H 'Content-Type: text/plain' --data-binary "$POST_BODY")"
json_is "frontend received the complete 23-byte POST body" "$POST_RESP" 'd["received_bytes"] == 23 and d["body"] == "reverse-proxy-test-body"'
json_is "shared backend received the same complete body" "$POST_RESP" 'd["backend"]["received_bytes"] == 23 and d["backend"]["body"] == "reverse-proxy-test-body"'
json_is "shared backend identifies itself" "$POST_RESP" 'd["backend"]["service"] == "shared-backend"'
json_is "frontend2 also reaches the shared backend" "$(http meow.ir "$HTTP_PORT" /backend-info)" 'd["frontend"] == "frontend2" and d["backend"]["service"] == "shared-backend"'

STREAM_FILE="$TMP/stream.out"
curl -sS -m 30 --resolve "myapp.ir:$HTTP_PORT:127.0.0.1" -o "$STREAM_FILE" "http://myapp.ir:$HTTP_PORT/stream/large"
STREAM_BYTES="$(wc -c <"$STREAM_FILE" | tr -d ' ')"
is "4 MiB response body streamed completely (4194304 bytes)" "$STREAM_BYTES" "4194304"
contains "stream starts with its begin marker" "$(head -c 64 "$STREAM_FILE")" "STREAM-BEGIN"
contains "stream ends with its end marker" "$(tail -c 64 "$STREAM_FILE")" "STREAM-END"

CHUNKED_BODY="$(http myapp.ir "$HTTP_PORT" /stream/chunked)"
contains "chunked response is relayed chunk by chunk" "$CHUNKED_BODY" "chunk 3 from"

# =============================================================================
log ""
log "=== TEST 4: connection-specific headers (RFC 9110 section 7.6.1) ==="
HDR="$(http myapp.ir "$HTTP_PORT" /headers -H 'Connection: X-Test' -H 'X-Test: request')"
json_is "X-Test nominated by Connection never reached the frontend" "$HDR" '"X-Test" not in d["headers"] and d["x_test_present"] is False'
json_is "the Connection header itself was removed" "$HDR" '"Connection" not in d["headers"] and d["connection_present"] is False'
json_is "X-Forwarded-For carries the real client IP" "$HDR" 'd["headers"]["X-Forwarded-For"][0] == "127.0.0.1"'
json_is "Host was rewritten to the destination" "$HDR" 'd["host_header"].startswith("127.0.0.1:") and d["host_header"] != "myapp.ir:18080"'
json_is "X-Request-Id reached the frontend" "$HDR" '"X-Request-Id" in d["headers"]'
json_is "ordinary request headers survive (User-Agent)" "$HDR" '"User-Agent" in d["headers"]'

RESP_HEADERS_FILE="$TMP/hop-headers.txt"
curl -sS -m 15 -D "$RESP_HEADERS_FILE" -o /dev/null --resolve "myapp.ir:$HTTP_PORT:127.0.0.1" "http://myapp.ir:$HTTP_PORT/headers/hop"
RESP_HEADERS="$(cat "$RESP_HEADERS_FILE")"
not_contains "response header X-Test was stripped" "$RESP_HEADERS" "X-Test"
not_contains "response Connection: X-Test was stripped" "$RESP_HEADERS" "Connection: X-Test"
contains "ordinary response header was preserved" "$RESP_HEADERS" "X-Keep-Me: still-here"

# =============================================================================
log ""
log "=== TEST 5: round-robin load balancing ==="
# Restart so the group's selection counter starts from zero: the first four
# requests of a fresh proxy must be frontend1, frontend2, frontend1, frontend2.
stop_proxy
start_proxy "$FUNCTIONAL_CONFIG" || exit 1
LB_SEQ=""
for _ in 1 2 3 4; do
	BODY="$(http myapp.ir "$HTTP_PORT" /lb)"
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
stop_proxy
start_proxy "$SHIPPED_CONFIG" || exit 1
RL_CODES=""
for _ in 1 2 3 4; do
	RL_CODES+="$(status_of myapp.ir /rl),"
done
is "client1: three requests succeed, the fourth is 429" "$RL_CODES" "200,200,200,429,"
is "client2 (127.0.0.2) has an independent allowance" \
	"$(curl -s -o /dev/null -w '%{http_code}' -m 15 --interface 127.0.0.2 --resolve "myapp.ir:$HTTP_PORT:127.0.0.1" "http://myapp.ir:$HTTP_PORT/rl")" "200"
contains "the 429 body explains the limit" "$(http myapp.ir "$HTTP_PORT" /rl)" "429 Too Many Requests"
if [[ "$RATE_LIMIT_WAIT" -gt 0 ]]; then
	log "waiting ${RATE_LIMIT_WAIT}s for the fixed window to expire ..."
	sleep "$RATE_LIMIT_WAIT"
	is "after the window expires client1 is allowed again" "$(status_of myapp.ir /rl)" "200"
else
	warn "window-expiry check skipped (RATE_LIMIT_WAIT=0)"
fi

stop_proxy
start_proxy "$FUNCTIONAL_CONFIG" || exit 1

# =============================================================================
log ""
log "=== TEST 7: raw TCP tunnel and concurrent HTTP ==="
if [[ -n "$SOCAT_PID" ]]; then
	TCP_OUT="$TMP/tcp.out"
	( { printf 'ssh-banner-line\n'; sleep 2; printf 'ssh-second-line\n'; } | nc -N 127.0.0.1 "$SSH_PORT" >"$TCP_OUT" ) &
	NC_PID=$!
	sleep 0.4
	contains "HTTP is still served while a raw TCP session is open" "$(http myapp.ir "$HTTP_PORT" /test)" "FRONTEND: frontend1"
	wait "$NC_PID" 2>/dev/null
	TCP_DATA="$(cat "$TCP_OUT")"
	contains "client bytes reached the destination (line 1)" "$TCP_DATA" "ssh-banner-line"
	contains "the tunnel stayed open for the second write after a pause (bidirectional)" "$TCP_DATA" "ssh-second-line"
else
	warn "raw TCP tunnel scenario skipped (socat unavailable)"
fi

# =============================================================================
log ""
log "=== TEST 8: backend failure isolation and HTTP 502 ==="
is "route is healthy before the failure" "$(status_of myapp.ir /fail)" "200"
kill "$FRONTEND1_PID" 2>/dev/null
wait "$FRONTEND1_PID" 2>/dev/null
sleep 0.4
is "stopped frontend1 -> 502 Bad Gateway" "$(status_of myapp.ir /fail)" "502"
contains "the other frontend still answers" "$(http myapp.ir "$HTTP_PORT" /meow)" "FRONTEND: frontend2"
is "the proxy itself did not crash" "$(status_of myapp.ir /meow)" "200"
FRONTEND_NAME=frontend1 BACKEND_URL=http://127.0.0.1:9000 PORT=8101 "$PYTHON" "$ROOT/frontends/frontend/frontend.py" >>"$TMP/frontend1-restart.log" 2>&1 &
FRONTEND1_PID=$!
wait_for_port 127.0.0.1 8101 && sleep 0.3

# =============================================================================
log ""
log "=== TEST 9: persistent logging and request correlation ==="
TRACE_HEADERS="$TMP/trace-headers.txt"
curl -sS -m 15 -D "$TRACE_HEADERS" -o /dev/null --resolve "myapp.ir:$HTTP_PORT:127.0.0.1" "http://myapp.ir:$HTTP_PORT/test"
REQ_ID="$(sed -n 's/^[Xx]-[Rr]equest-[Ii]d: *//p' "$TRACE_HEADERS" | tr -d '\r' | head -1)"
if [[ -z "$REQ_ID" ]]; then
	fail "the response did not carry an X-Request-Id header"
else
	pass "response carried request id $REQ_ID"
	TRACE_LINES="$(grep "request_id=$REQ_ID" "$TMP/proxy.log")"
	for event in request_received route_selected upstream_selected forwarded response_received completed; do
		contains "log contains event=$event for that request id" "$TRACE_LINES" "event=$event"
	done
	log "--- complete log trace for request $REQ_ID ---"
	log "$TRACE_LINES"
	if grep -q "$REQ_ID" "$TMP/frontend1.log" "$TMP/frontend1-restart.log" "$TMP/frontend2.log" 2>/dev/null; then
		pass "the frontend received the same request id (correlated end to end)"
	else
		warn "frontend log did not record the request id"
	fi
fi
contains "rate limiting is logged" "$(cat "$TMP/proxy.log")" "event=rate_limited"
contains "backend failure is logged" "$(cat "$TMP/proxy.log")" "event=forward_failed"
contains "TCP tunnel connections are logged" "$(cat "$TMP/proxy.log")" "event=tunnel_open"

# =============================================================================
log ""
log "=== SUMMARY ==="
log "passed: $PASS   failed: $FAIL"
log "evidence: $EVIDENCE"
[[ "$FAIL" -eq 0 ]] || exit 1
exit 0
