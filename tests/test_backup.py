from __future__ import annotations

import gzip
import json
from pathlib import Path

import httpx

from scripts.backup_supabase import encrypt_archive, fetch_table
from scripts.restore_supabase import decrypt_archive, restore_rows


def test_backup_export_reads_all_pages_without_truncation() -> None:
    source_rows = [{"id": f"{index:03d}", "name": f"Lead {index}"} for index in range(5)]
    requested_ranges: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_ranges.append(request.headers["range"])
        start, end = map(int, request.headers["range"].split("-"))
        page = source_rows[start : end + 1]
        if page:
            content_range = f"{start}-{start + len(page) - 1}/{len(source_rows)}"
        else:
            content_range = f"*/{len(source_rows)}"
        return httpx.Response(200, json=page, headers={"content-range": content_range})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = fetch_table(
            client,
            "https://project.supabase.co",
            "leads",
            {"apikey": "test", "Authorization": "Bearer test", "Prefer": "count=exact"},
            page_size=2,
        )

    assert result == source_rows
    assert requested_ranges == ["0-1", "2-3", "4-5"]


def test_restore_upserts_in_dependency_order_without_delete() -> None:
    requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path.rsplit("/", 1)[-1], request.url.params.get("on_conflict", "")))
        return httpx.Response(204)

    tables = {
        "leads": [{"id": "lead-1", "name": "Example"}],
        "clients": [{"id": "client-1", "name": "Example Client"}],
        "projects": [{"id": "project-1", "client_id": "client-1", "name": "Website"}],
        "proposals": [],
        "outreach_messages": [],
        "support_tickets": [],
        "activities": [],
        "email_events": [],
    }
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        counts = restore_rows("https://project.supabase.co", "service-key", tables, client=client)

    assert counts["leads"] == 1
    assert [item[1] for item in requests] == [
        "leads", "clients", "projects"
    ]
    assert all(method == "POST" and conflict == "id" for method, _, conflict in requests)


def test_backup_encryption_round_trips_and_checks_integrity(tmp_path: Path) -> None:
    plain = tmp_path / "payload.json.gz"
    encrypted = tmp_path / "payload.json.gz.enc"
    expected = {
        "format": "agencyos-logical-backup",
        "format_version": 1,
        "created_at": "2027-01-01T00:00:00+00:00",
        "project_ref": "agencyos",
        "table_counts": {"leads": 1},
        "tables": {
            "leads": [{"id": "lead-1", "name": "Example"}],
            "clients": [],
            "projects": [],
            "proposals": [],
            "outreach_messages": [],
            "support_tickets": [],
            "activities": [],
            "email_events": [],
        },
    }
    with gzip.open(plain, "wb") as stream:
        stream.write(json.dumps(expected).encode("utf-8"))

    encrypt_archive(plain, encrypted, "backup-encryption-key-with-32-chars")

    restored = decrypt_archive(encrypted, "backup-encryption-key-with-32-chars")
    assert restored == expected

    encrypted.with_suffix(encrypted.suffix + ".hmac").write_text("tampered\n", encoding="ascii")
    try:
        decrypt_archive(encrypted, "backup-encryption-key-with-32-chars")
    except RuntimeError as exc:
        assert "integrity verification failed" in str(exc).lower()
    else:
        raise AssertionError("Tampered backup unexpectedly passed integrity validation.")
