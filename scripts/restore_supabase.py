#!/usr/bin/env python3
"""Verify and restore an encrypted AgencyOS logical backup.

Default mode is a dry run. Applying a backup only upserts rows by their original IDs;
it never deletes rows created after the backup.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx

RESTORE_ORDER = (
    "leads",
    "clients",
    "projects",
    "proposals",
    "outreach_messages",
    "support_tickets",
    "activities",
    "email_events",
)


def decrypt_archive(encrypted: Path, key: str) -> dict[str, Any]:
    if len(key) < 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must be at least 32 characters.")
    mac_path = encrypted.with_suffix(encrypted.suffix + ".hmac")
    if not mac_path.exists():
        raise RuntimeError("Backup integrity file is missing.")
    actual_mac = hmac.new(key.encode("utf-8"), encrypted.read_bytes(), hashlib.sha256).hexdigest()
    expected_mac = mac_path.read_text(encoding="ascii").strip()
    if not hmac.compare_digest(actual_mac, expected_mac):
        raise RuntimeError("Backup integrity verification failed; the archive may be damaged or altered.")

    env = {**os.environ, "BACKUP_ENCRYPTION_KEY": key}
    with tempfile.TemporaryDirectory(prefix="agencyos-restore-") as temp:
        plain_path = Path(temp) / "agencyos.json.gz"
        subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "600000",
                "-in", str(encrypted), "-out", str(plain_path),
                "-pass", "env:BACKUP_ENCRYPTION_KEY",
            ],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        with gzip.open(plain_path, "rb") as stream:
            payload = json.loads(stream.read())

    if payload.get("format") != "agencyos-logical-backup" or payload.get("format_version") != 1:
        raise RuntimeError("The backup format is not supported.")
    if not isinstance(payload.get("tables"), dict):
        raise RuntimeError("The backup is missing its table data.")
    for table in RESTORE_ORDER:
        if not isinstance(payload["tables"].get(table), list):
            raise RuntimeError(f"The backup is missing the {table} table.")
    return payload


def restore_rows(
    base_url: str,
    service_key: str,
    tables: dict[str, list[dict[str, Any]]],
    *,
    client: httpx.Client | None = None,
) -> dict[str, int]:
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }
    owned_client = client is None
    session = client or httpx.Client(timeout=45.0)
    counts: dict[str, int] = {}
    try:
        for table in RESTORE_ORDER:
            rows = tables[table]
            for offset in range(0, len(rows), 200):
                response = session.post(
                    f"{base_url.rstrip('/')}/rest/v1/{table}",
                    params={"on_conflict": "id"},
                    headers=headers,
                    json=rows[offset : offset + 200],
                )
                response.raise_for_status()
            counts[table] = len(rows)
    finally:
        if owned_client:
            session.close()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Encrypted .json.gz.enc file")
    parser.add_argument("--apply", action="store_true", help="Upsert the backup rows into the target project")
    parser.add_argument("--confirm-project-ref", help="Required with --apply; must match the target Supabase project ref")
    parser.add_argument(
        "--allow-same-project",
        action="store_true",
        help="Permit a merge restore into the same project that created the backup",
    )
    args = parser.parse_args()

    try:
        key = os.environ.get("BACKUP_ENCRYPTION_KEY", "")
        payload = decrypt_archive(args.archive, key)
        source_ref = str(payload.get("project_ref", ""))
        counts = payload.get("table_counts") or {
            table: len(payload["tables"][table]) for table in RESTORE_ORDER
        }
        print(f"Backup timestamp: {payload.get('created_at', 'unknown')}")
        print(f"Source project ref: {source_ref or 'unknown'}")
        print("Rows in backup: " + ", ".join(f"{table}={counts.get(table, 0)}" for table in RESTORE_ORDER))

        if not args.apply:
            print("Dry run only. No records were written. Add --apply and --confirm-project-ref to restore.")
            return 0

        base_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        target_ref = base_url.removeprefix("https://").split(".", 1)[0] if base_url else ""
        if not base_url or not service_key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set for a restore.")
        if not args.confirm_project_ref or args.confirm_project_ref != target_ref:
            raise RuntimeError("The confirmation ref must exactly match the target Supabase project ref.")
        if source_ref and source_ref == target_ref and not args.allow_same_project:
            raise RuntimeError("Same-project restore is blocked by default. Use a separate recovery project where possible.")

        restored = restore_rows(base_url, service_key, payload["tables"])
        print("Rows upserted: " + ", ".join(f"{table}={count}" for table, count in restored.items()))
        print("Restore completed. No rows were deleted.")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, httpx.HTTPError) as exc:
        print(f"Restore failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
