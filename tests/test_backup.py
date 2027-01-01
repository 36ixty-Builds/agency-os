from __future__ import annotations

import gzip
import json
from pathlib import Path

import httpx
import pytest

from scripts.backup_supabase import encrypt_archive, fetch_table
from scripts.restore_supabase import RESTORE_ORDER, decrypt_archive, restore_rows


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


def test_restore_http_contract_batches_headers_and_order() -> None:
    tables = {name: [] for name in RESTORE_ORDER}
    tables["leads"] = [{"id": f"lead-{index:03d}", "name": f"Lead {index}"} for index in range(401)]
    tables["clients"] = [{"id": "client-1", "name": "Client"}]
    tables["outreach_messages"] = [{"id": "message-1", "body": "Approved message"}]
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        counts = restore_rows("https://recovery.example.test/", "recovery-service-key", tables, client=client)

    assert counts == {name: len(tables[name]) for name in RESTORE_ORDER}
    assert [request.url.path.rsplit("/", 1)[-1] for request in calls] == [
        "leads", "leads", "leads", "clients", "outreach_messages"
    ]
    assert all(request.method == "POST" for request in calls)
    assert all(dict(request.url.params) == {"on_conflict": "id"} for request in calls)
    for request in calls:
        assert request.headers["apikey"] == "recovery-service-key"
        assert request.headers["authorization"] == "Bearer recovery-service-key"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["prefer"] == "resolution=merge-duplicates,return=minimal"

    batches = [httpx.Response(204, content=request.content).json() for request in calls]
    assert [len(batch) for batch in batches] == [200, 200, 1, 1, 1]
    assert batches[0][0]["id"] == "lead-000"
    assert batches[0][-1]["id"] == "lead-199"
    assert batches[1][0]["id"] == "lead-200"
    assert batches[1][-1]["id"] == "lead-399"
    assert batches[2][0]["id"] == "lead-400"
    assert batches[3][0]["id"] == "client-1"
    assert batches[4][0]["id"] == "message-1"


def test_restore_error_propagates_and_rerun_completes_without_duplicates() -> None:
    tables = {name: [] for name in RESTORE_ORDER}
    tables["leads"] = [{"id": f"lead-{index:03d}", "name": f"Lead {index}"} for index in range(205)]
    tables["outreach_messages"] = [
        {"id": "message-1", "lead_id": "lead-000", "body": "Approved message"}
    ]
    stored: dict[str, dict[str, dict]] = {name: {} for name in RESTORE_ORDER}
    calls: list[tuple[str, int]] = []
    failed = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal failed
        table = request.url.path.rsplit("/", 1)[-1]
        rows = httpx.Response(204, content=request.content).json()
        calls.append((table, len(rows)))
        if table == "leads" and len(rows) == 5 and not failed:
            failed = True
            return httpx.Response(503, json={"detail": "Transient recovery endpoint failure"})
        for row in rows:
            stored[table][row["id"]] = row
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError) as error:
            restore_rows("https://recovery.example.test", "recovery-service-key", tables, client=client)
        assert error.value.response.status_code == 503
        assert calls == [("leads", 200), ("leads", 5)]
        assert list(stored["leads"]) == [f"lead-{index:03d}" for index in range(200)]
        assert stored["outreach_messages"] == {}

        # restore_rows performs no implicit retry. The caller reruns the same backup,
        # and merge-upserts make already-written rows safe to send again.
        counts = restore_rows("https://recovery.example.test", "recovery-service-key", tables, client=client)

    assert counts == {name: len(tables[name]) for name in RESTORE_ORDER}
    assert calls == [("leads", 200), ("leads", 5), ("leads", 200), ("leads", 5), ("outreach_messages", 1)]
    assert [len(stored[name]) for name in RESTORE_ORDER] == [205, 0, 0, 0, 1, 0, 0, 0]
    assert stored["leads"]["lead-000"]["name"] == "Lead 0"
    assert stored["leads"]["lead-204"]["name"] == "Lead 204"
    assert stored["outreach_messages"]["message-1"]["lead_id"] == "lead-000"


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
