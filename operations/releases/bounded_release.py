"""Fail-closed helpers for updating one entry in a reviewed release cohort."""


def merge_bounded_ledger(existing, generated, requested):
    """Replace exactly one requested ledger entry and preserve all others."""
    if len(generated) != 1 or generated[0].get("release") != requested:
        raise ValueError(
            "bounded release generation did not produce exactly its requested ledger entry"
        )
    if sum(1 for entry in existing if entry.get("release") == requested) != 1:
        raise ValueError(
            "existing cohort ledger does not contain exactly one requested release entry"
        )
    return [generated[0] if entry.get("release") == requested else entry for entry in existing]
