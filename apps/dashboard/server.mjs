// HTTPS front for the dashboard on the home LAN.
//
//   NODE_ENV=production node server.mjs
//
// Env: SIMKIVO_TLS_DIR (default ../../var/tls), SIMKIVO_HTTPS_PORT (8443),
//      SIMKIVO_HTTP_PORT (8080, redirects to HTTPS; empty disables),
//      SIMKIVO_ALLOW (comma-separated CIDRs allowed to connect, default loopback only;
//      add your LAN, e.g. 192.168.1.0/24, in local.env).
// The API stays on 127.0.0.1:8000 and is reached only through Next.js rewrites.
import { readFileSync } from "node:fs";
import { createServer as createHttp } from "node:http";
import { createServer as createHttps } from "node:https";
import { BlockList, isIPv4 } from "node:net";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import next from "next";

const here = dirname(fileURLToPath(import.meta.url));
const tlsDir = process.env.SIMKIVO_TLS_DIR ?? join(here, "../../var/tls");
const httpsPort = Number(process.env.SIMKIVO_HTTPS_PORT ?? 8443);
const httpPort = process.env.SIMKIVO_HTTP_PORT ?? "8080";
const allowSpec = process.env.SIMKIVO_ALLOW ?? "127.0.0.1/32,::1/128";

const allow = new BlockList();
for (const cidr of allowSpec.split(",").map((s) => s.trim()).filter(Boolean)) {
  const [addr, bits] = cidr.split("/");
  allow.addSubnet(addr, Number(bits), isIPv4(addr) ? "ipv4" : "ipv6");
}

function clientIp(req) {
  const a = req.socket.remoteAddress ?? "";
  return a.startsWith("::ffff:") ? a.slice(7) : a; // IPv4-mapped IPv6
}

function allowed(ip) {
  return ip && allow.check(ip, isIPv4(ip) ? "ipv4" : "ipv6");
}

const SECURITY_HEADERS = {
  "X-Frame-Options": "DENY",
  "Content-Security-Policy": "frame-ancestors 'none'",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "same-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};

const app = next({ dev: false, dir: here });
const handle = app.getRequestHandler();
await app.prepare();

const https = createHttps({
  key: readFileSync(join(tlsDir, "server.key")),
  cert: readFileSync(join(tlsDir, "server.crt")),
  minVersion: "TLSv1.2",
}, (req, res) => {
  const ip = clientIp(req);
  if (!allowed(ip)) {
    res.writeHead(403, { "content-type": "text/plain" }).end("forbidden\n");
    console.warn(`[web] refused ${ip} ${req.method} ${req.url}`);
    return;
  }
  // Our own values: never trust what the client sent for these.
  req.headers["x-forwarded-for"] = ip;
  req.headers["x-forwarded-proto"] = "https";
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) res.setHeader(k, v);
  handle(req, res);
});
https.listen(httpsPort, "0.0.0.0", () =>
  console.log(`[web] https://0.0.0.0:${httpsPort} (allow ${allowSpec})`));

if (httpPort) {
  createHttp((req, res) => {
    if (!allowed(clientIp(req))) {
      res.writeHead(403).end();
      return;
    }
    const host = (req.headers.host ?? "localhost").replace(/:\d+$/, "");
    res.writeHead(301, { location: `https://${host}:${httpsPort}${req.url ?? "/"}` }).end();
  }).listen(Number(httpPort), "0.0.0.0", () =>
    console.log(`[web] http://0.0.0.0:${httpPort} -> https redirect`));
}
