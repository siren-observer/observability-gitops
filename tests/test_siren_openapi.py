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
