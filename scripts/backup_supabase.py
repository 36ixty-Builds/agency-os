#!/usr/bin/env python3
"""Create an encrypted, off-site logical snapshot of AgencyOS public tables.

The archive is encrypted before it is written to the GitHub Actions artifact directory.
It contains application table data only; schema and migration history stay in Git.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

TABLES = (
    "leads",
    "clients",
    "projects",
    "proposals",
    "outreach_messages",
    "activities",
    "support_tickets",
    "email_events",
)
PAGE_SIZE = 500


def fetch_table(
    client: httpx.Client,
    base_url: str,
    table: str,
    headers: dict[str, str],
    *,
    page_size: int = PAGE_SIZE,
) -> list[dict[str, Any]]:
    """Fetch a table in bounded ranges and fail if PostgREST cannot confirm completeness."""
    rows: list[dict[str, Any]] = []
    offset = 0
    total: int | None = None
    while total is None or offset < total:
        end = offset + page_size - 1
        page_headers = {**headers, "Range-Unit": "items", "Range": f"{offset}-{end}"}
        response = client.get(
            f"{base_url}/rest/v1/{table}",
            params={"select": "*", "order": "id.asc", "limit": str(page_size)},
            headers=page_headers,
        )
        response.raise_for_status()
        content_range = response.headers.get("content-range", "")
        if content_range.endswith("/0"):
            if offset == 0 and not response.json():
                return []
            raise RuntimeError(f"Unexpected empty range while exporting {table}.")
        match = re.fullmatch(r"(\d+)-(\d+)/(\d+)", content_range)
        if not match:
            raise RuntimeError(
                f"Supabase did not return an exact Content-Range for {table}; refusing an incomplete backup."
            )
        range_start, range_end, range_total = map(int, match.groups())
        if range_start != offset:
            raise RuntimeError(f"Supabase returned a non-contiguous page for {table}.")
        if total is None:
            total = range_total
        elif total != range_total:
            raise RuntimeError(f"The row count for {table} changed during export; rerun the backup.")
        page = response.json()
        if not isinstance(page, list) or len(page) != range_end - range_start + 1:
            raise RuntimeError(f"Supabase returned an incomplete page for {table}.")
        rows.extend(page)
        offset += len(page)
        if not page:
            break
    if total is None or len(rows) != total:
        raise RuntimeError(f"Export count mismatch for {table}.")
    return rows


def encrypt_archive(plaintext: Path, encrypted: Path, key: str) -> Path:
    env = {**os.environ, "BACKUP_ENCRYPTION_KEY": key}
    subprocess.run(
        [
            "openssl", "enc", "-aes-256-cbc", "-salt", "-pbkdf2", "-iter", "600000",
            "-in", str(plaintext), "-out", str(encrypted),
            "-pass", "env:BACKUP_ENCRYPTION_KEY",
        ],
        check=True,
        env=env,
        stdout=subprocess.DEVNULL,
    )
    mac = hmac.new(key.encode("utf-8"), encrypted.read_bytes(), hashlib.sha256).hexdigest()
    mac_path = encrypted.with_suffix(encrypted.suffix + ".hmac")
    mac_path.write_text(mac + "\n", encoding="ascii")
    return mac_path


def create_backup(output_dir: Path) -> tuple[Path, Path, dict[str, int]]:
    base_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    encryption_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    if not base_url or not service_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")
    if len(encryption_key) < 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must be at least 32 characters.")

    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Prefer": "count=exact",
    }
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    encrypted = output_dir / f"agencyos-{timestamp}.json.gz.enc"
    counts: dict[str, int] = {}

    with httpx.Client(timeout=45.0) as client, tempfile.TemporaryDirectory(prefix="agencyos-backup-") as temp:
        tables: dict[str, list[dict[str, Any]]] = {}
        for table in TABLES:
            rows = fetch_table(client, base_url, table, headers)
            tables[table] = rows
            counts[table] = len(rows)

        payload = {
            "format": "agencyos-logical-backup",
            "format_version": 1,
            "created_at": datetime.now(UTC).isoformat(),
            "project_ref": base_url.removeprefix("https://").split(".", 1)[0],
            "table_counts": counts,
            "tables": tables,
        }
        plain_path = Path(temp) / "agencyos.json.gz"
        with gzip.open(plain_path, "wb", compresslevel=9) as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        mac_path = encrypt_archive(plain_path, encrypted, encryption_key)

    return encrypted, mac_path, counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("backup-artifacts"))
    args = parser.parse_args()
    try:
        encrypted, mac_path, counts = create_backup(args.output_dir)
    except (httpx.HTTPError, OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Backup failed: {exc}")
        return 1
    print(f"Encrypted backup created: {encrypted.name}")
    print(f"Integrity file created: {mac_path.name}")
    print("Rows exported: " + ", ".join(f"{name}={count}" for name, count in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
