from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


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
