"""Unit tests for LeaseStore: metadata patching and damaged-file handling."""

from pathlib import Path

import pytest

from leasora_api.services.ingest.lease_store import LeaseStore


def test_update_patches_only_specified_fields(tmp_path):
    store = LeaseStore(tmp_path / "leases.json")
    store.add(lease_id="lease_1", name="Test Lease", tenant="Jane", landlord="", chunk_count=5)

    updated = store.update("lease_1", {"rent_amount": "$2,000/month", "location": "123 Main St"})

    assert updated is not None
    assert updated.rent_amount == "$2,000/month"
    assert updated.location == "123 Main St"
    # Unspecified fields keep their placeholder / original value.
    assert updated.start_date == "Not yet extracted"
    assert updated.tenant == "Jane"


def test_update_returns_none_for_missing_lease(tmp_path):
    store = LeaseStore(tmp_path / "leases.json")

    result = store.update("does-not-exist", {"rent_amount": "$100"})

    assert result is None


def test_update_persists_across_store_instances(tmp_path):
    path = tmp_path / "leases.json"
    store = LeaseStore(path)
    store.add(lease_id="lease_1", name="Test Lease", tenant="", landlord="", chunk_count=1)
    store.update("lease_1", {"start_date": "2024-01-01"})

    reloaded = LeaseStore(path)
    lease = reloaded.get("lease_1")

    assert lease is not None
    assert lease.start_date == "2024-01-01"


def test_update_ignores_placeholder_echo(tmp_path):
    """Defense-in-depth: if the LLM ever echoes back the 'Not yet
    extracted' placeholder for a field, update() must not overwrite the
    existing value with that garbage. Other fields in the same call still
    apply normally.
    """
    store = LeaseStore(tmp_path / "leases.json")
    store.add(lease_id="lease_1", name="Test Lease", tenant="", landlord="", chunk_count=1)
    store.update("lease_1", {"start_date": "2024-01-01"})

    updated = store.update(
        "lease_1",
        {"start_date": "Not yet extracted", "location": "123 Main St"},
    )

    assert updated is not None
    # start_date keeps the real value; the placeholder echo is dropped.
    assert updated.start_date == "2024-01-01"
    # Sibling fields still apply.
    assert updated.location == "123 Main St"


def test_writing_to_a_damaged_store_keeps_the_old_file(tmp_path):
    """One bad byte must not cost every lease its record."""
    path = tmp_path / "leases.json"
    damaged = '{"lease_old": {"id": "lease_old", "name": "Keep me"'
    path.write_text(damaged)

    store = LeaseStore(path)
    store.add(lease_id="lease_new", name="New", tenant="", landlord="", chunk_count=1)

    backups = list(tmp_path.glob("leases.json.corrupt-*"))
    assert [b.read_text() for b in backups] == [damaged]
    assert [lease.id for lease in store.list_all()] == ["lease_new"]


def test_unreadable_store_is_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "leases.json"
    store = LeaseStore(path)
    store.add(lease_id="lease_old", name="Keep me", tenant="", landlord="", chunk_count=1)
    before = path.read_bytes()

    def deny(*_args, **_kwargs):
        raise PermissionError("locked by another process")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", deny)
        with pytest.raises(OSError):
            store.add(lease_id="lease_new", name="New", tenant="", landlord="", chunk_count=1)

    assert path.read_bytes() == before
