# Reverse Proxy — Phase 1 (Python implementation)

A from-scratch reverse proxy written in **Python 3** with **raw sockets and
threads only** — no `http.server`, no `http.client`, no `urllib`, no
`requests`, no `aiohttp`, no ready-made proxy. It supports HTTP/1.1 reverse
proxying (domain/path routing, header rewriting per RFC 9110 section 7.6.1,
round-robin load balancing, per-IP fixed-window rate limiting, streamed
responses) and a raw TCP tunnel for SSH. The whole environment runs with one
Docker Compose command.

> The assignment PDF forbids all HTTP and protocol-implementation packages for
> Python. The proxy uses only raw sockets and threads from the standard
> library.

## 1. Project objective

Receive client connections, select the destination from a configuration file,
forward HTTP requests and responses without using any HTTP library, stream
response bodies, balance load between two frontends, limit requests per client
IP, tunnel SSH traffic unchanged in both directions, log every request with a
correlation ID, and run as seven Docker nodes.

## 2. Architecture

```
client ──TCP──► listener ──► receiver (thread per connection)
                                  │
                ┌─────────────────┴─────────────────┐
                │ HTTP connection                   │ TCP/SSH connection
                ▼                                   ▼
       parse request                         connect to ssh.destination
       rate limit (per client IP)            forward bytes both ways
       route (domain + path)                 half-close on EOF
       load balance (round robin)            log tunnel_open / tunnel_closed
       rewrite headers + encode
       forward to destination (TCP)
       parse response + strip hop-by-hop
       stream body to client (32 KiB blocks)
       log request id through every step
```

Main modules:

| Module | Responsibility |
|---|---|
| `proxy/reverseproxy/config.py` | YAML config loading and validation |
| `proxy/reverseproxy/listener.py` | raw TCP socket listener |
| `proxy/reverseproxy/receiver.py` | accept loops, connection threads, semaphore, shutdown |
| `proxy/reverseproxy/parser/` | hand-written HTTP request/response parser |
| `proxy/reverseproxy/encoder.py` | RFC 9110 §7.6.1 header rewriting and serialization |
| `proxy/reverseproxy/router.py` | domain + path routing |
| `proxy/reverseproxy/loadbalancer.py` | round-robin per upstream group |
| `proxy/reverseproxy/ratelimiter.py` | per-IP fixed-window limiter |
| `proxy/reverseproxy/forwarder.py` | outbound TCP connection + send |
| `proxy/reverseproxy/relay.py` | response parsing + streamed relay |
| `proxy/reverseproxy/tunnel.py` | bidirectional raw TCP tunnel |
| `proxy/reverseproxy/logger.py` | persistent request-correlated log file |
| `proxy/reverseproxy/gateway.py` | HTTP pipeline and tunnel dispatch |

## 3. Network topology

```mermaid
flowchart TB
    C1[client1<br/>py-client1]
    C2[client2<br/>py-client2]

    P["proxy<br/>py-proxy<br/>Python reverse proxy<br/>:8080 HTTP · :2222 raw TCP<br/>aliases: myapp.ir, meow.ir"]

    F1["frontend1<br/>py-frontend1 :80"]
    F2["frontend2<br/>py-frontend2 :80"]

    B["backend<br/>py-backend · shared-backend :9000"]
    S["ssh-server<br/>py-ssh-server · ssh-backend :22"]

    C1 -->|HTTP / SSH| P
    C2 -->|HTTP / SSH| P
    P -->|HTTP| F1
    P -->|HTTP| F2
    F1 --> B
    F2 --> B
    P -->|raw TCP| S
```

All seven services are on the bridge network
`reverse-proxy-phase1-python-net`. Only `proxy` has the domain aliases
`myapp.ir` and `meow.ir`. Container names start with `py-` to mark the Python
stack.

## 4. Technology choices

| Part | Technology | Note |
|---|---|---|
| Reverse proxy | Python 3.12, standard library only: `socket`, `threading`, `dataclasses`, `typing` | no HTTP library; only raw sockets and I/O control, as the PDF requires |
| Config parsing | PyYAML 6.0.3 (`proxy/requirements.txt`) | data format library, not an HTTP library; installed with pip when the proxy image is built |
| Frontends, shared backend | Python 3.12 `http.server` + `urllib` | ordinary destination services; the prohibition applies to the proxy |
| SSH destination | real `sshd` (Alpine `openssh`) | receives the tunnel through the proxy |
| Clients | Alpine toolbox (`curl`, `openssh-client`) | requests originate from distinct containers/IPs |
| Orchestration | Docker Compose, one file at the root | proxy image built from `proxy/Dockerfile` on `python:3.12-slim` |

Compliance check (reproduce with):

```bash
grep -rn -E 'import (http|urllib|requests|httpx|aiohttp|socketserver|asyncio)|from (http|urllib|requests|httpx|aiohttp|socketserver|asyncio)' \
  proxy/reverseproxy proxy/main.py
# no output
```

## 5. Project structure

```
cn_prj_python/
├── docker-compose.yml          seven services, network, volume, aliases
├── README.md  REPORT.pdf  .gitignore
├── config/proxy.yaml           authoritative configuration (bind-mounted)
├── logs/.gitkeep
├── proxy/
│   ├── Dockerfile
│   ├── main.py
│   ├── reverseproxy/
│   │   ├── config.py  logger.py  listener.py  receiver.py  gateway.py
│   │   ├── parser/{__init__,reader,message,request,response,chunked,errors}.py
│   │   ├── encoder.py  router.py  loadbalancer.py  ratelimiter.py
│   │   └── forwarder.py  relay.py  tunnel.py
│   ├── requirements.txt        PyYAML 6.0.3 (configuration file parsing)
│   └── tests/                  96 unittest cases (7 files)
├── frontends/frontend/frontend.py
├── frontends/frontend1/Dockerfile  frontends/frontend2/Dockerfile
├── backend/main.py  backend/Dockerfile
├── ssh/Dockerfile  ssh/sshd_config  ssh/keys/id_ed25519(.pub)
├── clients/Dockerfile
├── tests/integration/run_all.sh       nine scenarios in Docker
├── tests/integration/local_verify.sh  nine scenarios natively
└── tests/expected/{docker-run.txt,local-run.txt}   real evidence
```

## 6. Prerequisites

* Docker Engine 20.10 or newer with the Docker Compose plugin (`docker compose`)
  or standalone `docker-compose` v2.
* For the native verification script only: Python 3.10+ (tested on 3.12 and
  3.14), `curl`, `socat`, `nc`.
* PyYAML 6.0.3 to read the YAML configuration. The proxy image installs it
  with `pip` from `proxy/requirements.txt` during the build; for native runs
  install it with `pip install -r proxy/requirements.txt`. The rest is the
  standard library.

## 7. Docker installation requirements

* Linux host (tested on Ubuntu 24.04) or Docker Desktop.
* The user running the commands must be allowed to talk to the Docker daemon
  (be in the `docker` group or use `sudo`).
* Base images used by the Dockerfiles: `python:3.12-slim` and `alpine:3.21`.
  The build installs PyYAML with `pip`, so it needs access to PyPI (or a local
  package mirror). If the base images are not present locally, the normal
  Docker registry access is enough.
* Ports 8080–8090 and 2222 on the host must be free. If another stack is using
  them, stop it first (`docker compose stop` in its folder).

## 8. How to build

```bash
docker compose build
```

## 9. How to run

```bash
docker compose up --build -d
docker compose ps
```

Expected: seven containers `Up`, with `py-backend`, `py-frontend1`,
`py-frontend2` `(healthy)` and `py-proxy` publishing `8080-8090` and `2222`.

## 10. How to stop

```bash
docker compose down            # containers + network (the log volume is kept)
docker compose down -v         # also remove the log volume
```

## 11. How to inspect containers

```bash
docker compose ps
docker compose logs --tail=30 proxy
docker compose exec client1 sh -c 'curl -sS http://myapp.ir:8080/test | head -5'
docker compose exec proxy sh -c 'cat /app/config/proxy.yaml | head -20'
```

## 12. How to inspect logs

```bash
docker compose exec proxy tail -n 20 /app/logs/proxy.log
docker compose exec proxy grep 'event=completed' /app/logs/proxy.log | tail -5
docker compose exec proxy grep 'request_id=<ID>' /app/logs/proxy.log
```

Every HTTP request gets one `request_id`; the same ID is sent to the backend
and returned to the client in `X-Request-Id`. TCP/SSH connections have a
`conn_id`. The log file lives on the named volume
`reverse-proxy-phase1-python-logs`, so it survives container restarts.

## 13. How to modify configuration

`config/proxy.yaml` is bind-mounted at `/app/config/proxy.yaml`. Edit it on
the host, then restart only the proxy — no rebuild:

```bash
docker compose restart proxy
```

To use a different file (a variant) without touching the shipped one, mount
it in `config/` and point `CONFIG_PATH` at it (the automated suite does this):

```bash
cp config/proxy.yaml config/proxy.alt.yaml   # then edit it
PROXY_CONFIG_PATH=/app/config/proxy.alt.yaml docker compose up -d --force-recreate proxy
# back to the shipped file
docker compose up -d --force-recreate proxy
```

Invalid configuration makes the proxy exit with status 2 and a message that
names the field:

```bash
docker compose exec proxy sh -c 'echo "listeners: {}" > /tmp/bad.yaml; CONFIG_PATH=/tmp/bad.yaml python3 main.py'; echo "exit=$?"
```

## 14. How to test HTTP routing

```bash
docker compose exec client1 curl -sS http://myapp.ir:8080/test    | grep FRONTEND
docker compose exec client2 curl -sS http://meow.ir:8080/test     | grep FRONTEND
docker compose exec client1 curl -sS http://myapp.ir:8080/website | grep FRONTEND
docker compose exec client1 curl -sS http://myapp.ir:8080/meow    | grep FRONTEND
docker compose exec client1 curl -s -o /dev/null -w '%{http_code}\n' http://myapp.ir:8080/nope   # 404
```

Expected `FRONTEND:` values in order: `frontend1`, `frontend2`, `frontend1`,
`frontend2`.

## 15. How to test load balancing

```bash
docker compose restart proxy && sleep 2
for i in 1 2 3 4; do
  docker compose exec -T client1 curl -sS http://myapp.ir:8080/lb | grep -o 'FRONTEND: frontend[12]'
done
```

Expected: `frontend1`, `frontend2`, `frontend1`, `frontend2`.

## 16. How to test rate limiting

The shipped configuration allows 3 requests per minute per client IP:

```bash
for i in 1 2 3 4; do
  docker compose exec -T client1 curl -s -o /dev/null -w '%{http_code} ' http://myapp.ir:8080/rl
done; echo                                   # 200 200 200 429
docker compose exec -T client2 curl -s -o /dev/null -w '%{http_code}\n' http://myapp.ir:8080/rl   # 200
sleep 62
docker compose exec -T client1 curl -s -o /dev/null -w '%{http_code}\n' http://myapp.ir:8080/rl   # 200
```

Each client container has its own IP, so client2 keeps its own allowance while
client1 is limited.

## 17. How to test SSH

```bash
docker compose exec client1 ssh -p 2222 tunnel@proxy hostname      # ssh-backend
```

The user/key are throwaway test credentials (`tunnel` / `phase1pass`, key in
`ssh/keys/`). A long session can be kept open while another client sends HTTP:

```bash
docker compose exec client1 ssh -p 2222 tunnel@proxy "sleep 5; hostname" &
sleep 1
docker compose exec client2 curl -sS http://myapp.ir:8080/test | grep FRONTEND
```

## 18. How to reproduce backend failures

```bash
docker compose exec client1 curl -s -o /dev/null -w '%{http_code}\n' http://myapp.ir:8080/fail   # 200
docker compose stop frontend1
sleep 1
docker compose exec client1 curl -s -o /dev/null -w '%{http_code}\n' http://myapp.ir:8080/fail   # 502
docker compose exec client2 curl -sS http://meow.ir:8080/test | grep FRONTEND                  # frontend2 works
docker compose start frontend1
```

The proxy logs `event=forward_failed` and keeps serving other routes.

## 19. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `port is already allocated` | Another process or container stack is using 8080–8090 or 2222. Stop it: `docker compose stop` in its folder. |
| `permission denied` on `/var/run/docker.sock` | Add your user to the `docker` group and open a new shell. |
| `docker: 'compose' is not a docker command` | Install the Docker Compose plugin (v2+) or use standalone `docker-compose` v2; `run_all.sh` falls back to it automatically. |
| `configuration error: ...` | The proxy prints the exact field and exits with status 2. Fix `config/proxy.yaml`. |
| `404 Not Found` for a known path | Check the `Host` header and `http.routes` in the config; paths match on a segment boundary. |
| `429 Too Many Requests` during a demo | The shipped limit is 3/min per client IP. Wait for the window to expire or use a config variant (see section 13). |
| `502 Bad Gateway` | The selected upstream is down (see section 18) or its address/port is wrong in `upstreams`. |
| `ssh: Connection refused` | The `proxy` container is not up yet, or port 2222 is taken on the host. |
| Frontend not healthy | `docker compose logs frontend1`; check `BACKEND_URL` reachability. |
| `pip`/network is blocked on the build host | The proxy image needs PyPI to install PyYAML (`proxy/requirements.txt`). With no network, build on a host that has it or use a local pip mirror. |

## 20. Known limitations

* **HTTP/1.1 only** — no TLS termination, HTTP/2, HTTP/3 or WebSockets (out of
  scope for Phase 1).
* **Request bodies are buffered** up to `limits.max_body_bytes` (16 MiB) to
  allow rewriting `Host` and `Content-Length`; response bodies are streamed
  and never fully buffered.
* **One backend connection per proxied request** (simpler failure isolation);
  client keep-alive is fully supported.
* **State is in memory** — round-robin counters and rate-limit windows reset
  when the proxy restarts. Logs persist on the Docker volume.
* **Thread per connection** — simple and safe for the expected load; bounded
  by `limits.max_connections` (512).
* **PyYAML dependency** — the proxy image installs PyYAML 6.0.3 (MIT licence)
  from `proxy/requirements.txt`; it is used only to read the YAML configuration
  file.

## Verification status

All tests were executed on this machine:

| Suite | Command | Result |
|---|---|---|
| Unit + pipeline tests | `cd proxy && python3 -m unittest discover -s tests` | **96 tests, OK** (7 files) |
| Nine scenarios, Docker | `tests/integration/run_all.sh` | **39 passed, 0 failed** — `tests/expected/docker-run.txt` |
| Nine scenarios, native | `tests/integration/local_verify.sh` | **50 passed, 0 failed** — `tests/expected/local-run.txt` |

