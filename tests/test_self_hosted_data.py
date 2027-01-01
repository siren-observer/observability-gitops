"""The self-hosted data endpoint: any OpenID provider, nobody by default, no replay from another endpoint."""
import http.client
import importlib.util
import json
import pathlib
import time
from http.server import ThreadingHTTPServer
from threading import Thread

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("siren_data", ROOT / "operations/self-hosted/siren_data.py")
data = importlib.util.module_from_spec(spec)
spec.loader.exec_module(data)

ISSUER, CLIENT, HOST, BINDING = "https://id.example.org/realms/main", "siren", "https://data.example.org", "b" * 43
SITE = "https://srn.observer"
RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC = ec.generate_private_key(ec.SECP256R1())
ENV = {"SIREN_PROMETHEUS_URL": "http://prometheus:9090", "SIREN_OIDC_ISSUER": ISSUER, "SIREN_OIDC_CLIENT_ID": CLIENT,
       "SIREN_PUBLIC_URL": HOST, "SIREN_ALLOWED_SUBJECTS": "ada, grace"}


def jwk(key, kid):
    kind = jwt.algorithms.RSAAlgorithm if key is RSA else jwt.algorithms.ECAlgorithm
    return {**json.loads(kind.to_jwk(key.public_key())), "kid": kid, "use": "sig"}


def token(key=RSA, alg="RS256", kid="r", **changes):
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": "ada", "aud": CLIENT, "iat": now, "exp": now + 300,
              "nonce": data.nonce_for(HOST, BINDING), **changes}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm=alg, headers={"kid": kid})


def verifier(calls=None, **env):
    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url.endswith("/openid-configuration"):
            return {"issuer": ISSUER, "jwks_uri": "https://id.example.org/keys"}
        return {"keys": [jwk(RSA, "r"), jwk(EC, "e")]}
    return data.Verifier(data.Config({**ENV, **env}), fetch)


def test_rsa_and_ec_tokens_are_accepted():
    v = verifier()
    assert v.check(token(), BINDING) == "ada"
    assert v.check(token(EC, "ES256", "e", aud=[CLIENT, "other"], azp=CLIENT), BINDING) == "ada"


@pytest.mark.parametrize("changes", [
    {"iss": "https://evil.example"}, {"aud": "another-app"}, {"exp": int(time.time()) - 120}, {"azp": "another-app"},
    {"nonce": None}, {"nonce": "x"}, {"exp": None}, {"sub": None},
    {"nonce": data.nonce_for("https://evil.example", BINDING)},
])
def test_wrong_claims_are_refused(changes):
    with pytest.raises(data.Denied) as e:
        verifier().check(token(**changes), BINDING)
    assert e.value.status == 401


def test_forged_signatures_are_refused():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    unsigned = jwt.encode({"iss": ISSUER, "sub": "ada"}, None, algorithm="none", headers={"kid": "r"})
    shared = jwt.encode({"iss": ISSUER, "sub": "ada", "aud": CLIENT}, "s" * 64, algorithm="HS256", headers={"kid": "r"})
    for bad in (token(other), token(EC, "ES256", "r"), unsigned, shared, "", "a.b.c"):
        with pytest.raises(data.Denied) as e:
            verifier().check(bad, BINDING)
        assert e.value.status == 401
    for binding in (None, "", "c" * 43):
        with pytest.raises(data.Denied):
            verifier().check(token(), binding)


def test_nobody_is_allowed_by_default_and_the_caller_learns_their_subject():
    for listed in ("", "grace"):
        with pytest.raises(data.Denied) as e:
            verifier(SIREN_ALLOWED_SUBJECTS=listed).check(token(), BINDING)
        assert (e.value.status, e.value.body["subject"]) == (403, "ada")
    assert verifier(SIREN_ALLOWED_SUBJECTS="*").check(token(sub="anyone"), BINDING) == "anyone"


def test_unknown_keys_do_not_flood_the_provider():
    calls = []
    v = verifier(calls)
    for _ in range(5):
        with pytest.raises(data.Denied):
            v.check(token(kid="unknown"), BINDING)
    assert len(calls) == 2


def test_configuration_is_strict():
    for bad in ({"SIREN_OIDC_ISSUER": "http://id.example.org"}, {"SIREN_PUBLIC_URL": HOST + "/path"},
                {"SIREN_ALLOWED_SITES": "*"}, {"SIREN_OIDC_CLIENT_ID": ""}):
        with pytest.raises(SystemExit):
            data.Config({**ENV, **bad})


@pytest.fixture
def server():
    config = data.Config(ENV)
    lens = data.load_views(config)
    seen = []

    def answer(expr, *_a, **_k):
        seen.append(expr)
        return [{"metric": {"namespace": "shop", "pod": "cart-1"}, "labels": {"namespace": "shop", "pod": "cart-1"},
                 "value": [0, "3"], "points": [(0, 3.0)]}] if "restarts" in expr else []
    # Replace the network only; the label translation under test stays in place.
    lens._VIEW_CACHE.clear()
    translate = {name: getattr(lens, name) for name in ("prom_instant", "prom_range")}
    for f in translate.values():
        for cell in f.__closure__:
            if callable(cell.cell_contents) and cell.cell_contents.__name__ in translate:
                cell.cell_contents = answer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), data.handler(config, verifier(), lens))
    srv.seen = seen
    Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def ask(srv, path, method="GET", origin=SITE, **headers):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    c.request(method, path, headers={"Origin": origin, **headers})
    r = c.getresponse()
    return r.status, r.headers, r.read()


def test_views_need_a_sign_in_and_only_listed_sites_can_read(server):
    signed = {"Authorization": "Bearer " + token(), "Siren-Binding": BINDING}
    status, headers, body = ask(server, "/v1/views/triage?range=24h", **signed)
    assert status == 200 and headers["X-Siren-Mode"] == "private" and headers["Access-Control-Allow-Origin"] == SITE
    pods = [s["labels"]["subject"] for s in json.loads(body)["series"] if s["labels"]["kind"] == "pod"]
    assert "shop/cart-1" in pods and not any("exported_" in e for e in server.seen)
    assert ask(server, "/v1/views/triage")[0] == 401
    assert ask(server, "/v1/views/strands", **signed)[0] == 404
    assert ask(server, "/v1/views/triage?range=9y", **signed)[0] == 400
    for path in ("/mcp", "/login", "/api/whoami", "/"):
        assert ask(server, path, **signed)[0] == 404
    assert "Access-Control-Allow-Origin" not in ask(server, "/v1/views/triage", origin="https://evil.example", **signed)[1]


def test_discovery_and_preflight_are_public(server):
    status, _, body = ask(server, "/.well-known/siren.json")
    assert status == 200 and json.loads(body)["issuer"] == ISSUER and json.loads(body)["client_id"] == CLIENT
    status, headers, _ = ask(server, "/v1/views/triage", "OPTIONS")
    assert status == 204 and "Siren-Binding" in headers["Access-Control-Allow-Headers"]
