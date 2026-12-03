# LAN access: HTTPS and login

[日本語](README.ja.md)

```
Client PC ── https://<server>:8443 ──▶ server.mjs (Next.js, TLS, IP allowlist, security headers)
  (SIMKIVO_ALLOW)        http :8080 → https     │ forwards /api/*
                                                ▼
                                   simkivo-api (127.0.0.1:8000, login required)
```

| Item | Implementation |
|---|---|
| Exposure | Web on 0.0.0.0:8443 (http :8080 redirects to https). Sources limited to `SIMKIVO_ALLOW` (loopback by default; add your LAN in `local.env`). The API listens on localhost only |
| Encryption | Server certificate from a local CA (ECDSA P-256, TLS 1.2+). Names: host name, `.local` name, the machine's IP addresses |
| Authentication | User name and password (scrypt). Signed session cookie (HttpOnly, Secure, SameSite=Strict, 7 days). 5 failures lock the source for 10 minutes |
| CSRF | State-changing requests need the `X-SIMKIVO-CSRF` header (cross-site pages cannot set it) |
| Separation | Runs, chats and events are returned only to their owner |

## First setup (on the server)

```bash
uv run simkivo-api user add USERNAME    # asks for the password twice
scripts/services.sh start               # creates the certificate if needed, starts API and web
scripts/services.sh status | stop | restart
```

`infra/web/serve.sh start | stop | restart | status` is an alternative launcher with the same settings.

## Trust the CA on client PCs (once)

Copy `var/tls/ca.crt` (**never `ca.key`**) to each client and install it as a trusted root:

- **macOS**: `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`
- **Windows**: open `ca.crt` → Install Certificate → Local Machine → Trusted Root Certification Authorities
- **iPhone / iPad**: send the file, install the profile, then enable it in Settings → General → About → Certificate Trust Settings

Then open `https://<server>.local:8443` (or `https://<server-ip>:8443`).

## Operation

- Renew the certificate (every 397 days) or after an IP address change: `infra/web/gen-tls.sh`, then restart. The CA stays the same, so clients need nothing.
- Change a password: `uv run simkivo-api user passwd NAME` (signs that user out everywhere).
- Logs: `var/api.log`, `var/dashboard.log` (refused sources are logged).
