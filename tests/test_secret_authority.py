import importlib.util
import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_binder():
    path = ROOT / "operations/releases/bind_sops_source.py"
    spec = importlib.util.spec_from_file_location("bind_sops_source", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_observability_source_has_no_portable_secret_authority():
    documents = yaml.safe_load_all(
        (ROOT / "clusters/re8ch/resources.yaml").read_text()
    )

    for document in documents:
        if not isinstance(document, dict):
            continue
        assert document.get("kind") != "Secret"
        assert "sops" not in document


def test_compiled_releases_have_no_secret_objects():
    for path in (ROOT / "releases").glob("*/resources.yaml"):
        for document in yaml.safe_load_all(path.read_text()):
            if not isinstance(document, dict):
                continue
            assert document.get("kind") != "Secret", path
            assert "sops" not in document, path


def test_repository_recipient_is_scoped_to_binding_envelopes():
    config = yaml.safe_load((ROOT / ".sops.yaml").read_text())
    [rule] = config["creation_rules"]

    assert rule["path_regex"] == r"^bindings/.*\.sops\.yaml$"
    assert rule["encrypted_regex"] == "^(data|stringData)$"
    assert rule["age"].startswith("age1")


def test_generated_secret_binds_ordered_source_before_rendering(tmp_path):
    path = tmp_path / "secret.sops.yaml"
    document = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "tenant-doubao-auth", "namespace": "tenant-infrastructure"},
        "stringData": {"app-secret": "ENC[AES256_GCM,data:test]"},
        "sops": {"age": [{"recipient": "age1test", "enc": "ciphertext"}], "mac": "ENC[AES256_GCM,data:mac]"},
    }
    path.write_text(yaml.safe_dump(document, sort_keys=False))

    binder = load_binder()
    binder.bind(path)

    bound = yaml.safe_load(path.read_text())
    source = bound.pop(binder.SOURCE_FIELD)
    assert json.loads(source) == bound
    assert list(json.loads(source)) == list(document)
