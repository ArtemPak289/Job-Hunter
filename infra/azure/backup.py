"""Consistent SQLite backup. Runs on the VM using its scoped managed identity."""

import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from email.utils import formatdate
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

DB = Path("/srv/job-hunter/data/job_radar.db")
DEST = Path("/var/backups/job-hunter")


def verify(path: Path) -> None:
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Snapshot failed integrity check")
        conn.execute("SELECT id FROM vacancies LIMIT 1").fetchone()


def snapshot(source: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        temp = Path(scratch) / "snapshot"
        with (
            closing(
                sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(temp)) as dst,
        ):
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        verify(temp)
        temp.chmod(0o600)
        temp.replace(target)


def upload(path: Path, account: str) -> None:
    if not re.fullmatch("jh[a-z0-9]{13}", account):
        raise ValueError("Invalid storage account")
    opener = build_opener(ProxyHandler({}))
    auth = Request(
        "http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fstorage.azure.com%2F",
        headers={"Metadata": "true"},
    )
    with opener.open(auth, timeout=10) as response:
        token = json.load(response)["access_token"]
    with path.open("rb") as stream:
        request = Request(
            f"https://{account}.blob.core.windows.net/snapshots/{path.name}",
            method="PUT",
            data=stream,
            headers={
                "Authorization": f"Bearer {token}",
                "x-ms-version": "2022-11-02",
                "x-ms-blob-type": "BlockBlob",
                "x-ms-date": formatdate(usegmt=True),
                "Content-Type": "application/octet-stream",
                "Content-Length": str(path.stat().st_size),
            },
        )
        with opener.open(request, timeout=120) as response:
            if response.status != 201:
                raise OSError("Storage did not confirm backup")


def daily() -> None:
    path = DEST / datetime.now(UTC).strftime("%Y-%m-%d.db")
    snapshot(DB, path)
    for old in sorted(DEST.glob("????-??-??.db"))[:-3]:
        old.unlink()
    account = Path("/etc/job-hunter/account").read_text().strip()
    # The container role assignment may still be propagating at first boot.
    for attempt in range(4):
        try:
            upload(path, account)
            return
        except HTTPError as exc:
            if exc.code != 403 or attempt == 3:
                raise
            time.sleep(20 * (attempt + 1))


if __name__ == "__main__":
    os.umask(0o077)
    daily()
