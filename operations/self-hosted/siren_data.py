#!/usr/bin/env python3
"""Siren data endpoint for your own cluster, signed in with your own identity provider.

  GET /.well-known/siren.json   which provider and client this endpoint trusts (public)
  GET /v1/views/<view>?range=   the same views srn.observer draws, real names, sign-in required
  GET /healthz

It reuses the read-only queries of ops_lens.py and nothing else from it: no RE8CH login,
no membership service, no anonymous view, no PromQL from callers. See README.md.
"""
import base64
import hashlib
import json
import os
import pathlib
import re
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "clusters/re8ch/ops-lens") if len(HERE.parents) > 1 else str(HERE)]
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
VIEWS = ("signals", "triage", "nodes", "workloads", "alerts", "scheduling")
KEY_RETRY = 30       # an unknown key id asks the provider again at most this often
KEY_LIFE = 3600


class Denied(Exception):
    def __init__(self, status, error, **extra):
        super().__init__(error)
        self.status, self.body = status, {"error": error, **extra}


def web_address(value, name):
    """An https address without a query; plain http only on this computer."""
    url = urllib.parse.urlsplit(value)
    local = url.hostname in ("localhost", "127.0.0.1")
    if (url.scheme != "https" and not (url.scheme == "http" and local)) or not url.hostname \
            or url.query or url.fragment or url.username:
        raise SystemExit("%s must be an https address" % name)
    return value


class Config:
    def __init__(self, env):
        def need(name):
            if not env.get(name):
                raise SystemExit(name + " is required")
            return env[name]
        self.prometheus = need("SIREN_PROMETHEUS_URL").rstrip("/")
        self.alerts = env.get("SIREN_ALERTS_URL", self.prometheus).rstrip("/")
        self.issuer = web_address(need("SIREN_OIDC_ISSUER"), "SIREN_OIDC_ISSUER")
        self.client_id = need("SIREN_OIDC_CLIENT_ID")
        public = urllib.parse.urlsplit(web_address(need("SIREN_PUBLIC_URL"), "SIREN_PUBLIC_URL"))
        if public.path not in ("", "/"):
            raise SystemExit("SIREN_PUBLIC_URL must not have a path")
        self.origin = "%s://%s" % (public.scheme, public.netloc.lower())
        split = lambda name, default="": {v.strip() for v in env.get(name, default).split(",") if v.strip()}
        # Empty means nobody. "*" means everyone the provider signs in to this client.
        self.subjects = split("SIREN_ALLOWED_SUBJECTS")
        self.sites = split("SIREN_ALLOWED_SITES", "https://srn.observer")
        if "*" in self.sites:
            raise SystemExit("SIREN_ALLOWED_SITES must name each site")
        # kube-state-metrics without honorLabels reports exported_pod and exported_namespace.
        self.pod_prefix = env.get("SIREN_POD_LABEL_PREFIX", "")
        if self.pod_prefix not in ("", "exported_"):
            raise SystemExit("SIREN_POD_LABEL_PREFIX must be empty or exported_")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def fetch_json(url):
    with urllib.request.build_opener(NoRedirect).open(urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": "siren-data"}), timeout=10) as r:
        return json.loads(r.read(1 << 20))


class Verifier:
    """Checks an OpenID Connect ID token against one pinned issuer and client."""

    def __init__(self, config, fetch=fetch_json):
        self.config, self.fetch = config, fetch
        self.keys, self.read_at, self.tried_at = {}, 0.0, float("-inf")
        self.lock = threading.Lock()

    def key(self, kid):
        with self.lock:
            now = time.monotonic()
            stale = kid not in self.keys or now - self.read_at > KEY_LIFE
            if stale and now - self.tried_at >= KEY_RETRY:
                self.tried_at = now
                try:
                    about = self.fetch(self.config.issuer.rstrip("/") + "/.well-known/openid-configuration")
                    if about.get("issuer") != self.config.issuer:
                        raise ValueError("issuer mismatch")
                    found = {}
                    for raw in self.fetch(web_key_address(about["jwks_uri"]))["keys"]:
                        if raw.get("use", "sig") == "sig" and raw.get("kty") in ("RSA", "EC", "OKP"):
                            try:
                                found[raw.get("kid")] = jwt.PyJWK(raw)
                            except jwt.PyJWTError:
                                continue
                    self.keys, self.read_at = found, now
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    if kid not in self.keys:
                        raise Denied(503, "identity provider unreachable") from None
            if kid not in self.keys:
                raise Denied(401, "sign-in rejected")
            return self.keys[kid]

    def check(self, token, binding):
        """Return the subject, or raise Denied."""
        if not token:
            raise Denied(401, "sign-in required")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGORITHMS or "crit" in header:
                raise Denied(401, "sign-in rejected")
            key = self.key(header.get("kid"))
            claims = jwt.decode(token, key.key, algorithms=[header["alg"]], audience=self.config.client_id,
                                issuer=self.config.issuer, leeway=30,
                                options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]})
        except (jwt.PyJWTError, ValueError, TypeError):
            raise Denied(401, "sign-in rejected") from None
        if claims.get("azp", self.config.client_id) != self.config.client_id:
            raise Denied(401, "sign-in rejected")
        # The site derives the nonce from this endpoint's own address, so a token that was
        # handed to another endpoint cannot be replayed here.
        want = nonce_for(self.config.origin, binding)
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", binding or "") or not isinstance(claims["nonce"], str) \
                or not secrets.compare_digest(want.encode(), claims["nonce"].encode()):
            raise Denied(401, "sign-in was made for another data address")
        if "*" not in self.config.subjects and claims["sub"] not in self.config.subjects:
            raise Denied(403, "not on the access list", subject=claims["sub"])
        return claims["sub"]


def web_key_address(value):
    url = urllib.parse.urlsplit(value)
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("insecure key address")
    return value


def nonce_for(origin, binding):
    digest = hashlib.sha256(("%s\n%s" % (origin, binding or "")).encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def load_views(config):
    """ops_lens pointed at this cluster's Prometheus, with its pod labels translated."""
    os.environ.update(OPS_LENS_RAW_URL=config.prometheus, OPS_LENS_ANALYTICS_URL=config.alerts, OPS_LENS_AUTH="off")
    import ops_lens
    ops_lens.DATASOURCES.update(raw=config.prometheus, analytics=config.alerts)
    if not config.pod_prefix:
        def plain(expr):
            return expr.replace("exported_namespace", "namespace").replace("exported_pod", "pod")

        def renamed(labels):
            if "pod" not in labels:
                return labels
            return {{"pod": "exported_pod", "namespace": "exported_namespace"}.get(k, k): v for k, v in labels.items()}
        instant, ranged = ops_lens.prom_instant, ops_lens.prom_range
        ops_lens.prom_instant = lambda expr, *a, **k: [
            {**r, "metric": renamed(r.get("metric", {}))} for r in instant(plain(expr), *a, **k)]
        ops_lens.prom_range = lambda expr, *a, **k: [
            {**r, "labels": renamed(r["labels"])} for r in ranged(plain(expr), *a, **k)]
    return ops_lens


def handler(config, verifier, lens):
    class Handler(BaseHTTPRequestHandler):
        server_version = "siren-data"
        timeout = 30

        def log_message(self, *_args):
            pass

        def send(self, status, body=None, headers=()):
            data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            origin = self.headers.get("Origin")
            # Answer with the configured name, never with what the caller sent.
            site = next((s for s in config.sites if s == origin), None)
            if site:
                self.send_header("Access-Control-Allow-Origin", site)
                self.send_header("Access-Control-Expose-Headers", "X-Siren-Mode")
            for k, v in (("Vary", "Origin"), ("Content-Type", "application/json"), ("Content-Length", str(len(data))),
                         ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), *headers):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.send(204, headers=(("Access-Control-Allow-Methods", "GET"), ("Access-Control-Max-Age", "600"),
                                    ("Access-Control-Allow-Headers", "Authorization, Siren-Binding")))

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/healthz":
                return self.send(200, {"ok": True})
            if url.path == "/.well-known/siren.json":
                return self.send(200, {"version": 1, "issuer": config.issuer, "client_id": config.client_id,
                                       "views": list(VIEWS)})
            if not url.path.startswith("/v1/views/"):
                return self.send(404, {"error": "not found"})
            try:
                kind, _, token = (self.headers.get("Authorization") or "").partition(" ")
                verifier.check(token.strip() if kind.lower() == "bearer" else "", self.headers.get("Siren-Binding"))
                view = url.path[len("/v1/views/"):]
                span = (urllib.parse.parse_qs(url.query).get("range") or ["6h"])[0]
                if view not in VIEWS:
                    raise Denied(404, "unknown view")
                doc = lens.cached_view(view, span, False)
            except Denied as e:
                return self.send(e.status, e.body)
            except ValueError:
                return self.send(400, {"error": "unknown range"})
            # Prometheus answered none of the queries: say so instead of drawing an empty cluster.
            if not doc["series"] and doc["failed"]:
                return self.send(503, {"error": "metrics unavailable"})
            return self.send(200, doc, (("X-Siren-Mode", "private"),))
    return Handler


def serve(env, port=None):
    config = Config(env)
    port = int(env.get("SIREN_PORT", "8080")) if port is None else port
    server = ThreadingHTTPServer((env.get("SIREN_BIND", "0.0.0.0"), port),
                                 handler(config, Verifier(config), load_views(config)))
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    srv = serve(os.environ)
    print("siren-data listening on :%d" % srv.server_address[1], flush=True)
    srv.serve_forever()
