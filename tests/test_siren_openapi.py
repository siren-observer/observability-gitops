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
    runtime, = [c for c in spec["containers"] if c["name"] == "ops-lens"]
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


@pytest.mark.parametrize("plan", ["siren-monthly-v1", "siren-usage-v1"])
def test_paid_siren_read_is_bound_to_grant_and_zero_credit_settlement(api, monkeypatch, plan):
    import time
    lens, request = api
    path = "/v1/paid/" + plan + "/panel"
    uid = "11111111-1111-1111-1111-111111111111"
    quota = "22222222-2222-2222-2222-222222222222"
    obligation = "33333333-3333-3333-3333-333333333333"
    args = {"id": "targets"}
    assert request(path, args, "ordinary")[0] == 401
    lens._jwt_claims = lambda _: {"iss": lens.INVOCATION_ISSUER}
    issued = int(time.time()) - 1
    lens.invocation_identity = lambda _: dict(orgs=["customer"], sub=uid, filters=["restricted"], jti="j", iat=issued)
    monkeypatch.delenv("OPS_LENS_PROVIDER_TOKEN_FILE", raising=False)
    assert request(path, args, "invocation")[0] == 503
    grant = dict(tenant="customer", payer="re8ch:user:" + uid, plan=plan, service="siren-observer/observability.v1")
    access = dict(grant, allowed=False, quota_id=quota, obligation_id=obligation)
    reads = []
    lens.call_tool = lambda *a: reads.append(a) or {"ok": True}
    writes = []
    row = {}

    def post(route, body):
        if route == "software-access/provider":
            assert body == grant
            return access
        if route == "bifurcate/measurements":
            assert body["quota"] == quota and body["quantity"] == "1"
            writes.append(body)
            row.update(id=uid, quota_id=quota, event_id=body["event_id"], quantity=1,
                       evidence_sha256=body["evidence_sha256"], charge_atoms=0, state="recorded")
            return row
        assert route == "bifurcate/measurements/" + uid + "/settle"
        return dict(row, state="settled", charge_atoms=charge)

    lens.billing_post = post
    assert request(path, args, "invocation")[0] == 403
    access.update(allowed=True, tenant="other")
    assert request(path, args, "invocation")[0] == 503
    assert not reads
    access.update(tenant="customer")
    assert request(path, {}, "invocation")[0] == 400
    assert not writes
    charge = 1
    assert request(path, args, "invocation")[0] == 503
    charge = 0
    assert request(path, args, "invocation") == (200, {"ok": True})
    assert writes[0] == writes[1]
    assert request("/v1/panel", args, "invocation")[0] == 200
    assert len(writes) == 2


def test_supplier_bearer_never_uses_invocation_or_follows_redirects(api, tmp_path, monkeypatch):
    import io
    lens, _ = api
    token = tmp_path / "provider"
    projected = projection()
    token.write_text(projected)
    monkeypatch.setenv("OPS_LENS_PROVIDER_TOKEN_FILE", str(token))

    class Opener:
        def open(self, req, timeout):
            assert req.full_url == "https://api.re8ch.com/payment/v1/software-access/provider"
            assert req.get_header("Authorization") == "Bearer " + projected
            assert req.get_header("X-siren-provider") == "workload"
            assert not req.has_header("Cookie")
            response = io.BytesIO(b'{"allowed":false}')
            response.status = 200
            return response

    monkeypatch.setattr(lens.urllib.request, "build_opener", lambda *_: Opener())
    assert lens.billing_post("software-access/provider", {}) == {"allowed": False}
    with pytest.raises(lens.BillingUnavailable):
        lens.NoBillingRedirect().redirect_request()


def projection(**changes):
    import base64
    import time
    now = int(time.time())
    claims = {"sub": "system:serviceaccount:observability-system:ops-lens-siren-provider",
              "iss": "https://kubernetes.default.svc.cluster.local", "aud": ["re8ch-siren-provider"],
              "iat": now, "exp": now + 600, "kubernetes.io": {"pod": {"uid": "test"}}}
    claims.update(changes)
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return "header." + payload + ".signature"


def test_workload_auth_is_independent_and_rotation_is_immediate(api, tmp_path, monkeypatch):
    import io
    lens, request = api
    token = tmp_path / "provider"
    monkeypatch.setenv("OPS_LENS_PROVIDER_TOKEN_FILE", str(token))
    seen = []

    class Probe:
        def open(self, req, timeout):
            assert req.full_url == "https://api.re8ch.com/payment/v1/software-access/provider/ready"
            assert req.get_method() == "GET" and req.data is None
            assert req.get_header("X-siren-provider") == "workload"
            assert not req.has_header("Cookie")
            seen.append(req.get_header("Authorization"))
            response = io.BytesIO(b'{"ready":true}')
            response.status = 200 if len(seen) == 1 else 401
            return response

    monkeypatch.setattr(lens.urllib.request, "build_opener", lambda *_: Probe())
    assert request("/provider-readyz") == (503, {"ready": False})
    for invalid in ["", "customer", projection(aud=["re8ch-usage"]), projection(aud=["re8ch-siren-provider", "extra"]),
                    projection(sub="re8ch:user:123"), projection(iss="foreign"), projection(exp=1),
                    projection(iat=1), projection(**{"kubernetes.io": {}})]:
        token.write_text(invalid)
        assert request("/provider-readyz", token="ignored") == (503, {"ready": False})
        with pytest.raises(lens.BillingUnavailable):
            lens.billing_post("software-access/provider", {})
    assert not seen
    first, second = projection(jti="first"), projection(jti="second")
    token.write_text(first)
    assert request("/provider-readyz") == (200, {"ready": True})
    assert request("/provider-readyz") == (200, {"ready": True})
    replacement = tmp_path / "next"
    replacement.write_text(second)
    replacement.replace(token)
    assert request("/provider-readyz") == (503, {"ready": False})
    assert seen == ["Bearer " + first, "Bearer " + second]
    assert request("/healthz")[0] == 200


def test_only_siren_container_gets_a_dedicated_read_only_projection():
    import yaml
    from test_ops_lens_siren import LENS
    spec = next(yaml.safe_load_all((LENS.parent / "ops-lens.yaml").read_text()))["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "ops-lens-siren-provider"
    assert spec["automountServiceAccountToken"] is False
    token = next(v for v in spec["volumes"] if v["name"] == "siren-provider")
    assert token["projected"] == {"defaultMode": 0o400, "sources": [{"serviceAccountToken": {
        "path": "token", "audience": "re8ch-siren-provider", "expirationSeconds": 600}}]}
    for container in spec["initContainers"] + spec["containers"]:
        assert container["securityContext"]["runAsUser"] == 65532
        mounts = [m for m in container["volumeMounts"] if m["name"] == "siren-provider"]
        if container["name"] == "ops-lens":
            assert mounts == [{"mountPath": "/var/run/siren-provider", "name": "siren-provider", "readOnly": True}]
            assert container["readinessProbe"]["httpGet"]["path"] == "/healthz"
            assert {"name": "OPS_LENS_PROVIDER_TOKEN_FILE", "value": "/var/run/siren-provider/token"} in container["env"]
        else:
            assert mounts == []


@pytest.mark.parametrize("quantity,accepted", [
    ("1.000000000", True), ("1", True), ("1.000000001", False), ("10", False), ("1e0", False)])
def test_wire_measurement_creation_then_settlement(monkeypatch, tmp_path, quantity, accepted):
    import io
    lens = load()
    token = tmp_path / "provider"
    token.write_text(projection())
    monkeypatch.setenv("OPS_LENS_PROVIDER_TOKEN_FILE", str(token))
    measurement = "11111111-1111-4111-8111-111111111111"
    quota = "22222222-2222-4222-8222-222222222222"
    grant = dict(tenant="buyer", payer="user", quota_id=quota, obligation_id="purchase")
    replies = []

    class Payment:
        def open(self, req, timeout):
            assert req.get_header("X-siren-provider") == "workload"
            path = "https://api.re8ch.com/payment/v1/bifurcate/measurements"
            body = json.loads(req.data)
            if not replies:
                assert req.full_url == path and body["quantity"] == "1"
                row = dict(id=measurement, quota_id=quota, event_id=body["event_id"],
                           evidence_sha256=body["evidence_sha256"], charge_atoms="0",
                           quantity=quantity, state="recorded")
                status = 201
            else:
                assert req.full_url == path + "/" + measurement + "/settle" and body == {}
                row = dict(replies[0], state="settled")
                status = 200
            replies.append(row)
            response = io.BytesIO(json.dumps(row).encode())
            response.status = status
            return response

    monkeypatch.setattr(lens.urllib.request, "build_opener", lambda *_: Payment())
    args = (dict(jti="invocation", iat=1700000000), grant, "/panel", {"id": "targets"})
    if accepted:
        lens.record_paid_read(*args)
        assert [r["state"] for r in replies] == ["recorded", "settled"]
    else:
        with pytest.raises(lens.BillingUnavailable):
            lens.record_paid_read(*args)
        assert len(replies) == 1
