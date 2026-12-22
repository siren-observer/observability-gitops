import http.client
import json
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from test_ops_lens_siren import load


@pytest.fixture
def api():
    lens = load()
    lens.AUTH_MODE = "required"
    lens.PUBLIC_URL = "https://siren.service.re8ch.com"
    server = ThreadingHTTPServer(("127.0.0.1", 0), lens.Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()

    def request(path, data=None, token=None):
        conn = http.client.HTTPConnection(*server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request("GET" if data is None else "POST", path, json.dumps(data), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    try:
        yield lens, request
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_contract_and_denial(api):
    lens, request = api
    code, spec = request("/openapi.json")
    assert code == 200 and spec["openapi"] == "3.1.0"
    assert spec["servers"] == [{"url": lens.PUBLIC_URL}]
    for path, item in spec["paths"].items():
        op = item["post"]
        assert op["operationId"] in ("siren_panel", "siren_correlation")
        assert op["x-re8ch-scopes"] == ["siren.read"]
        schema = op["requestBody"]["content"]["application/json"]["schema"]
        assert not schema["additionalProperties"]
        assert request(path, {})[0] == 401
    lens.AUTH_MODE = "off"
    assert request("/v1/panel", {"id": "targets"})[0] == 503


def test_fixed_inputs_and_scoped_correlation(api):
    lens, request = api
    lens.resolve_identity = lambda token: {"filters": ["scope"]} if token == "test" else None

    def samples(expr, start, end, step, ds):
        assert lens._REQ.filters == ["scope"]
        assert expr in lens.SIGNALS.values()
        return [(i * step, float(i)) for i in range(40)]

    lens.one_series = samples
    lens.prom_instant = lambda *args: []
    assert request("/v1/panel", {"id": "targets"}, "test") == (
        200, {"panel": "targets", "datasource": "raw", "data": []})
    params = {"left": "cpu", "right": "memory", "range": "24h"}
    status, result = request("/v1/correlation", params, "test")
    assert status == 200 and "exprs" not in result
    assert result["pairs"][0]["level"]["pearson"] == 1
    for bad in [{"expr": "up"}, {"left": "memory"}, {"range": "10y"}, {"left": "up"}]:
        assert request("/v1/correlation", {**params, **bad}, "test")[0] == 400


def test_catalog_delegation_only_for_installed_siren_reads(api, monkeypatch):
    import time
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    lens, request = api
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    key.update(kid="reviewed", use="sig", alg="RS256")
    monkeypatch.setenv("OPS_LENS_INVOCATION_KEYS", json.dumps([key]))
    lens.ORG_SCOPES = {"tenant": ["restricted"], "re8ch": "*"}
    lens.resolve_identity = lambda _: pytest.fail("unexpected fallback")
    claims = dict(sub="member", jti="unique", iss=lens.INVOCATION_ISSUER, aud=[lens.SIREN_AUDIENCE],
                  exp=int(time.time()) + 90, active_org_ref="tenant", owner_org_ref="re8ch",
                  binding_ref="installed", tool_ref=lens.SIREN_TOOL, scopes=["siren.read"])

    def token(**overrides):
        return jwt.encode({**claims, **overrides}, private, algorithm="RS256", headers={"kid": "reviewed"})

    def read(bearer):
        return request("/v1/panel", {"id": "targets"}, bearer)[0]

    assert read(token()) == 401
    monkeypatch.setenv("OPS_LENS_INVOCATION_BINDINGS", '{"tenant":"installed"}')
    lens.siren_read = lambda path, body: {"scope": lens._REQ.filters, "org": lens._REQ.ident["orgs"]}
    assert request("/v1/panel", {"id": "targets"}, token()) == (
        200, {"scope": ["restricted"], "org": ["tenant"]})
    assert request("/v1/correlation", {}, token())[0] == 200
    assert request("/api/whoami", token=token())[0] == 401
    assert request("/mcp", {}, token())[0] == 401
    for change in (dict(iss="other"), dict(aud="other"), dict(aud=[lens.SIREN_AUDIENCE, "other"]),
                   dict(active_org_ref="re8ch"), dict(binding_ref="other"), dict(owner_org_ref="other"),
                   dict(tool_ref="other"), dict(exp=1), dict(exp=int(time.time()) + 900),
                   dict(scopes=[]), dict(scopes=["siren.read", "extra"])):
        assert read(token(**change)) == 401
    forged = jwt.encode(claims, rsa.generate_private_key(public_exponent=65537, key_size=2048),
                        algorithm="RS256", headers={"kid": "reviewed"})
    assert read(forged) == 401
    monkeypatch.delenv("OPS_LENS_INVOCATION_KEYS")
    assert read(token()) == 401


def test_offline_verifier_uses_matching_python_base_and_readonly_mount():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    spec = next(yaml.safe_load_all((root / "clusters/re8ch/ops-lens.yaml").read_text()))["spec"]["template"]["spec"]
    runtime, = spec["containers"]
    init, = spec["initContainers"]
    assert (root / "operations/ops-lens/Dockerfile").read_text().splitlines()[0] == "FROM " + runtime["image"]
    assert init["image"].startswith("ghcr.io/siren-observer/ops-lens-runtime@sha256:")
    assert init["securityContext"]["runAsNonRoot"]
    assert init["securityContext"]["allowPrivilegeEscalation"] is False
    assert {"name": "dependencies", "mountPath": "/dependencies", "readOnly": True} in runtime["volumeMounts"]
    assert {"name": "PYTHONPATH", "value": "/dependencies"} in runtime["env"]
    script = init["command"][-1]
    assert "cryptography.libs" in script and "from jwt.algorithms import RSAAlgorithm" in script
    compile(script, "<offline dependencies>", "exec")
