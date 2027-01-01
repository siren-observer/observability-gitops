"""Which service ops-lens asks about a token."""
import importlib.util
import io
import json
import pathlib
import urllib.error

import pytest

LENS = pathlib.Path(__file__).resolve().parents[1] / "clusters/re8ch/ops-lens/ops_lens.py"
OPAQUE = "x" * 43


@pytest.fixture
def lens(monkeypatch):
    spec = importlib.util.spec_from_file_location("ops_lens", LENS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.asked = []

    def urlopen(req, timeout):
        mod.asked.append(req)
        if req.get_header("Authorization").endswith("refused"):
            raise urllib.error.HTTPError(req.full_url, 403, "no", {}, None)
        return io.BytesIO(json.dumps(mod.rows).encode())
    mod.rows = [{"tenant_ref": "re8ch", "role": "member"}]
    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    return mod


def test_each_token_goes_to_its_own_issuer(lens):
    assert lens.resolve_identity(OPAQUE)["orgs"] == ["re8ch"]
    assert lens.resolve_identity("a.e30.c")["orgs"] == ["re8ch"]
    biziops, re8ch = lens.asked
    assert (biziops.full_url, biziops.get_method()) == (
        "https://bzops.net/identity/rpc/my_tenant_runtime_memberships", "POST")
    assert (re8ch.full_url, re8ch.get_method()) == (lens.MEMBERSHIP_URL, "GET")


def test_refused_or_foreign_person_sees_nothing(lens):
    with pytest.raises(lens.AuthError, match="rejected"):
        lens.resolve_identity("refused")
    lens.rows = [{"tenant_ref": "someone-else"}]
    with pytest.raises(lens.AuthError, match="has access"):
        lens.resolve_identity(OPAQUE)
