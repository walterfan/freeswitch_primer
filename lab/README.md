# Four-container SIP lab

```text
Browser ──HTTPS──> OpenResty ──HTTP──> web-phone (SIP.js)
Browser ──WSS────> OpenResty ──WS────> OpenSIPS ──SIP──> FreeSWITCH
Browser <────────────── DTLS-SRTP / ICE ───────────────> FreeSWITCH
API client ─HTTPS + Bearer token─> OpenResty ─HTTP + Basic auth─> FreeSWITCH
```

OpenSIPS is the signaling proxy and gateway into FreeSWITCH. FreeSWITCH is
the registrar, authenticates account `1000@lab.invalid`, and handles media.
The only dialplan destination is **9196**, an echo test. Provider/PSTN routing
needs your provider settings and is intentionally not configured.

## Start

Requires Docker Engine/Desktop with Compose v2, OpenSSL, and
[mkcert](https://github.com/FiloSottile/mkcert) for browser-trusted localhost TLS.
The FreeSWITCH and OpenSIPS images use `linux/amd64`; Apple Silicon needs
Docker's amd64 emulation. The bridge subnet `172.30.50.0/24` must be unused.

From this directory:

```sh
umask 077
cp .env.example .env
```

Edit `.env`: set `LAB_RTP_IP` to your Docker host's LAN IPv4 address reachable
from the browser (on macOS, `ipconfig getifaddr en0` is often useful). Set each
of `SIP_PASSWORD`, `FS_API_PASSWORD`, and `API_TOKEN` to a **different** output of
`openssl rand -hex 24`. Empty values prevent Compose startup.

Create a locally trusted certificate, then start the stack:

```sh
mkdir -p certs
mkcert -install
mkcert -cert-file certs/localhost.crt -key-file certs/localhost.key localhost 127.0.0.1 ::1
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

`mkcert -install` installs its local development CA in your trust store; keep
that CA's private key private. `.env` and `certs/` are Git-ignored. Never commit
credentials or keys, and do not disable browser certificate validation.

Open **https://localhost:8443**, enter `SIP_PASSWORD`, register, allow microphone
access, then click **Call 9196**. Use headphones to avoid acoustic feedback.
The password remains in browser memory only. Registration failures may take a
moment to appear; disconnect or reload before retrying.

Native SIP clients can also use `127.0.0.1:5060`, domain/realm `lab.invalid`,
username `1000`, and `SIP_PASSWORD`, with UDP or TCP transport.

## FreeSWITCH API through OpenResty

Only these read-only routes are exposed. Both require
`Authorization: Bearer <API_TOKEN>`; request arguments cannot select arbitrary
FreeSWITCH commands.

| Route | FreeSWITCH command |
| --- | --- |
| `GET /api/status` | `status` |
| `GET /api/channels` | `show channels as json` |

For example, after exporting `API_TOKEN` from your private `.env` into your shell:

```sh
curl --fail --header "Authorization: Bearer $API_TOKEN" https://localhost:8443/api/status
curl --fail --header "Authorization: Bearer $API_TOKEN" https://localhost:8443/api/channels
```

Without a token, expect HTTP 401. Unknown API commands return 404; write methods
are denied. API requests are rate-limited. FreeSWITCH's HTTP API and ESL port
are not published to the host; ESL is not loaded in this minimal config.

## Verify and stop

```sh
docker compose exec opensips opensips -C -f /etc/opensips/opensips.cfg
docker compose exec openresty openresty -t
docker compose logs --tail=100 freeswitch opensips openresty
docker compose down
```

Verify registration, echo audio in both directions, authenticated API access,
and rejection without a token. `service_healthy` checks FreeSWITCH's HTTP status;
it does not establish that a browser call or media path works.

For silent calls, check `LAB_RTP_IP`, host firewall rules, and UDP
**16384–16483**. These media ports bind to `LAB_RTP_IP`; HTTPS and native SIP
bind to loopback. Docker Desktop must forward those UDP ports to its VM.
This lab has no STUN/TURN service: restrictive NAT or remote browsers need
additional network configuration. Remote browser access also requires new
certificate names, published HTTPS, and matching CSP/Origin settings.

Runtime configuration, registrations, and generated DTLS certificates are
ephemeral. Restarting/recreating services can end calls. No recordings or
persistent call history are configured. Internal SIP/HTTP/WS links use the
private Docker bridge; browser HTTPS/WSS and WebRTC media are encrypted.

## Dependencies and review

- [OpenSIPS official image](https://github.com/OpenSIPS/docker-opensips): `3.6`
  (maintained LTS series, mutable patch tag).
- [FreeSWITCH community image](https://github.com/PatrickBaus/freeswitch-docker/pkgs/container/freeswitch-docker):
  `1.10.12-5`, with FHS paths and the selected modules. Override
  `FREESWITCH_IMAGE` only with a compatible image. This is a third-party image;
  review/update it and pin image digests when reproducibility is required.
- [OpenResty official image](https://github.com/openresty/docker-openresty):
  `1.29.2.4-1-alpine`.
- Web phone: official `node:24.11.0-alpine` build stage and
  `nginx:1.28.0-alpine` runtime; npm `sip.js@0.21.2` and `zod@3.25.76`.
  Dependencies are served locally; install scripts are disabled.

Review card: local browser/SIP/API entry points; fixed destinations and API
allowlists; private environment credentials; trusted TLS and DTLS-SRTP;
SIP digest and API bearer authentication; SIP traces and proxy access logging
disabled; no recordings; bounded sessions/media ports. No native code is added. Image
vulnerability scans and live SIP/media tests remain deployment checks.
