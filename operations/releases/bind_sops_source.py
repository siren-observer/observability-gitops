#!/usr/bin/env python3
"""Bind the encrypted document's original traversal order before rendering."""

import argparse
import json
from pathlib import Path

import yaml


SOURCE_FIELD = "_re8chSopsSource"


def bind(path: Path) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or "sops" not in document or SOURCE_FIELD in document:
        raise ValueError("expected one unbound SOPS document")
    document[SOURCE_FIELD] = json.dumps(document, separators=(",", ":"))
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    bind(args.path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
