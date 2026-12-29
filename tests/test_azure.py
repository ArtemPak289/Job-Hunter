"""Stage 7. No Azure credentials, calls to real providers or actual SSH."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from infra.azure import backup, release
from scripts import azure_deploy as deploy
from src.config import Settings
from src.db import Database

SUB = "12345678-abcd-abcd-abcd-123456789abc"
ACCOUNT = "jh" + "a" * 13
QUOTA = "AzureForStudents_2018-01-01"
SHA = "a" * 40


def subscription(monkeypatch, quota=QUOTA, limit="On", state="Enabled"):
    fake = Mock(
        side_effect=[
            {"environmentName": "AzureCloud", "id": SUB},
            {
                "subscriptionId": SUB,
                "state": state,
                "subscriptionPolicies": {"quotaId": quota, "spendingLimit": limit},
            },
        ]
    )
    monkeypatch.setattr(deploy, "az", fake)
    return fake


@pytest.mark.parametrize(
    ("quota", "limit", "state"),
    [
        (QUOTA, "Off", "Enabled"),
        (QUOTA, "CurrentPeriodOff", "Enabled"),
        (QUOTA, None, "Enabled"),
        ("PayAsYouGo", "On", "Enabled"),
        (None, "On", "Enabled"),
        (QUOTA, "On", "Disabled"),
        ("AzureForStudentsStarter", "On", "Enabled"),
    ],
)
def test_spending_guard_blocks_before_mutations(monkeypatch, quota, limit, state):
    fake = subscription(monkeypatch, quota, limit, state)
    with pytest.raises(SystemExit, match="spending limit"):
        deploy.student_subscription()
    assert [c.args[:2] for c in fake.call_args_list] == [
        ("account", "show"),
        ("rest", "--method"),
    ]


def test_group_and_size_restrictions(monkeypatch):
    subscription(monkeypatch)
    assert deploy.student_subscription() == SUB
    start = "2026-01-01T00:00:00Z"
    fake = Mock(
        side_effect=[
            True,
            {
                "location": "west",
                "tags": {"managedBy": "JobHunter", "budgetStart": start},
            },
            True,
            {"location": "west", "tags": {}},
            [{"name": deploy.SKU, "restrictions": ["quota"]}],
        ]
    )
    monkeypatch.setattr(deploy, "az", fake)
    assert deploy.group_start(SUB, "west") == start
    with pytest.raises(SystemExit, match="owner"):
        deploy.group_start(SUB, "west")
    with pytest.raises(SystemExit, match="unavailable"):
        deploy.check_region(SUB, "west")


def test_budget_failure_never_starts_vm(monkeypatch):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "ssh-rsa EXAMPLE")
    fake = Mock(side_effect=[{}, {"properties": {"provisioningState": "Failed"}}])
    monkeypatch.setattr(deploy, "az", fake)
    with pytest.raises(SystemExit, match="budget"):
        deploy.provision(SUB, "west", None, "job@example.org", "8.8.8.8", Path("test"))
    assert fake.call_count == 2
    assert "budget" in fake.call_args.args and "main" not in fake.call_args.args


def test_ssh_trust_only_azure_pinned_key(monkeypatch, tmp_path):
    key = tmp_path / "id"
    msg = {"message": "[stdout]\nssh-ed25519 " + "A" * 68 + " test\n"}
    monkeypatch.setattr(deploy, "az", lambda *a: {"value": [msg]})
    cmd = deploy.ssh_command(SUB, "8.8.8.8", key)
    assert "StrictHostKeyChecking=yes" in cmd
    assert (
        key.with_suffix(".known_hosts").read_text()
        == "8.8.8.8 ssh-ed25519 " + "A" * 68 + "\n"
    )
    msg["message"] = "ssh-ed25519 " + "B" * 68
    with pytest.raises(SystemExit, match="changed"):
        deploy.ssh_command(SUB, "8.8.8.8", key)
    msg["message"] = "unavailable"
    with pytest.raises(SystemExit, match="cancelled"):
        deploy.ssh_command(SUB, "8.8.8.8", key)
    with pytest.raises(SystemExit):
        deploy.public_ip("127.0.0.1")
    with pytest.raises(ValueError):
        deploy.public_ip("0.0.0.0/0")


def example(tmp_path, **kwargs):
    profile = tmp_path / "test.md"
    profile.write_text("Synthetic profile")
    return Settings(
        bot_token="1234:fake",
        my_chat_id=11,
        profile_path=str(profile),
        tg_api_id=42,
        tg_api_hash="synthetic",
        tg_folder_name="Jobs '21",
        db_path=str(tmp_path / "local.db"),
        **kwargs,
    )


def test_transfer_is_allowlisted_and_manual(tmp_path):
    c = example(
        tmp_path,
        dry_run=False,
        app_mode="approved_apply",
        llm_provider="gemini",
        gemini_api_key="unused-model-key",
        hh_token="unused-hh-token",
        icloud_enabled=True,
        icloud_user="user",
        icloud_app_password="app-pass",
        tg_channels=[-1000001],
    )
    (tmp_path / "tg_userbot.session").write_text("private session")
    path = tmp_path / "runtime.env"
    deploy.runtime(c, path)
    assert path.stat().st_mode & 0o077 == 0
    cloud = Settings(_env_file=path)
    assert (
        cloud.tg_folder_name == c.tg_folder_name and cloud.tg_channels == c.tg_channels
    )
    assert cloud.bot_token == c.bot_token and cloud.icloud_app_password == "app-pass"
    assert cloud.dry_run and cloud.app_mode == "assist" and not cloud.auto_apply_enabled
    assert cloud.llm_provider == "none" and not cloud.translate_uz_with_llm
    assert not cloud.hh_token and not cloud.gemini_api_key
    assert "DB_PATH" not in path.read_text()
    archive = deploy.package(c, tmp_path, ACCOUNT)
    with tarfile.open(archive) as tar:
        assert {
            "runtime.env",
            "profile.md",
            "filters.yaml",
            "account",
            "host.sh",
        } <= set(tar.getnames())
        assert all(not f.endswith((".session", ".db")) for f in tar.getnames())
    assert (
        b"unused-" not in archive.read_bytes()
        and b"private session" not in archive.read_bytes()
    )
    with pytest.raises(SystemExit, match="icloud"):
        deploy.runtime(example(tmp_path, apple_mail_enabled=True), tmp_path / "bad")


def test_plan_is_read_only(monkeypatch, tmp_path):
    (tmp_path / ".env").touch()
    c = example(tmp_path)
    fake = subscription(monkeypatch)
    results = list(fake.side_effect) + [
        [{"name": deploy.SKU, "restrictions": []}],
        False,
    ]
    fake.side_effect = results
    monkeypatch.setattr(deploy, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(deploy, "load_settings", lambda: c)
    monkeypatch.setattr(deploy.shutil, "which", lambda x: x)
    monkeypatch.setattr(sys, "argv", ["launcher", "--plan", "--admin-ip", "8.8.8.8"])
    monkeypatch.setattr(deploy.os, "umask", lambda n: None)
    deploy.main()
    assert fake.call_count == 4
    assert not c.resolved_db_path.exists()


async def test_consistent_snapshot_and_failed_replacement(tmp_path):
    source = tmp_path / "jobs.db"
    dest = tmp_path / "snapshot.db"
    async with Database(source) as db:
        await db.put("example", "first")
        backup.snapshot(source, dest)
        await db.put("example", "second")
    assert dest.stat().st_mode & 0o777 == 0o600
    with pytest.raises(sqlite3.Error):
        backup.snapshot(tmp_path / "missing", dest)
    with closing(sqlite3.connect(dest)) as conn:
        assert conn.execute(
            "SELECT value FROM state WHERE name='example'"
        ).fetchone() == ("first",)
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_upload_is_scoped_to_azure_storage(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    path.write_bytes(b"data")
    response = io.BytesIO()
    response.status = 201
    op = Mock()
    op.open.side_effect = [io.BytesIO(b'{"access_token":"temporary"}'), response]
    monkeypatch.setattr(backup, "build_opener", lambda *args: op)
    backup.upload(path, ACCOUNT)
    imds, put = [call.args[0] for call in op.open.call_args_list]
    assert imds.host == "169.254.169.254" and imds.get_header("Metadata") == "true"
    assert put.full_url == f"https://{ACCOUNT}.blob.core.windows.net/snapshots/test.db"
    assert (
        put.get_method() == "PUT"
        and put.get_header("Authorization") == "Bearer temporary"
    )
    with pytest.raises(ValueError):
        backup.upload(path, "other.example.org")


def test_only_green_main_push_can_release(monkeypatch):
    run = dict(
        head_sha=SHA,
        head_branch="main",
        event="push",
        head_repository={"full_name": release.REPO},
        status="completed",
        conclusion="success",
    )

    def check(**values):
        data = {"workflow_runs": [{**run, **values}]}
        monkeypatch.setattr(
            release, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(data).encode())
        )
        return release.verified(SHA)

    assert check()
    assert not check(head_sha="b" * 40)
    assert not check(status="queued")
    assert not check(conclusion="failure")
    assert not check(event="pull_request")
    assert not check(head_repository={"full_name": "example/fork"})


@pytest.mark.skipif(sys.platform != "linux", reason="Ubuntu host script uses flock")
def test_failed_release_rolls_back_and_holds(tmp_path, monkeypatch):
    script = tmp_path / "host.sh"
    script.write_text(
        (deploy.INFRA / "host.sh")
        .read_text()
        .replace("/opt/job-hunter", str(tmp_path))
        .replace("/run/job-hunter", f"{tmp_path}/job-hunter")
    )
    (tmp_path / "current").write_text(SHA)
    (tmp_path / "release.py").write_text("print('ready')")
    (tmp_path / "backup.py").write_text(
        "from pathlib import Path\nDB=DEST=Path('.')\ndef snapshot(db,out): out.touch()"
    )
    new = "b" * 40
    for name, source in {
        "git": f"echo {new}",
        "docker": 'if [[ "$*" == *" up "* ]]; then echo "$RELEASE_SHA" >> starts; [[ "$RELEASE_SHA" == '
        + SHA
        + " ]]; fi",
    }.items():
        path = tmp_path / name
        path.write_text("#!/bin/bash\n" + source + "\n")
        path.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    cmd = ["bash", str(script), "update"]
    assert subprocess.run(cmd).returncode == 1
    assert (tmp_path / "hold").exists() and (tmp_path / "before-update.db").exists()
    assert (tmp_path / "current").read_text() == SHA
    subprocess.run(cmd, check=True)
    assert (tmp_path / "starts").read_text().splitlines() == [new, SHA]


def test_cloud_init_and_compose():
    config = yaml.safe_load((deploy.INFRA / "host-init.yaml").read_text())
    assert {"docker.io", "docker-buildx", "docker-compose-v2"} <= set(
        config["packages"]
    )
    assert "169.254.169.254/32" in config["write_files"][0]["content"]
    worker = yaml.safe_load((deploy.INFRA / "compose.yaml").read_text())["services"][
        "hunter"
    ]
    assert (
        "ports" not in worker and worker["read_only"] and worker["cap_drop"] == ["ALL"]
    )
    assert "/etc/job-hunter/runtime.env:/app/.env:ro" in worker["volumes"]


def test_status_needs_success_message(monkeypatch):
    fake = Mock(
        side_effect=[
            {"value": [{"message": "[stdout]\nOK\nJOB_HUNTER_OK\n[stderr]"}]},
            {"value": [{"message": "[stdout]\n[stderr]\nagent error"}]},
        ]
    )
    monkeypatch.setattr(deploy, "az", fake)
    deploy.status(SUB)
    with pytest.raises(SystemExit, match="health check"):
        deploy.status(SUB)


def test_full_launch_sequence_uses_stdin_and_waits_for_first_backup(
    monkeypatch, tmp_path
):
    c = example(tmp_path)
    calls = []

    def run(args, **kw):
        assert kw["check"]
        assert all(c.bot_token not in arg for arg in args)
        if "stdin" in kw:
            assert kw["stdin"].read() == b"test tar"
        calls.append(args)

    monkeypatch.setattr(subprocess, "run", run)
    archive = tmp_path / "bundle"
    archive.write_bytes(b"test tar")
    deploy.launch(c, SHA, ["ssh", "host"], archive)
    assert calls[0][-1].startswith("sudo -n bash -c ")
    assert calls[2][1] == "-t"
    assert [cmd[-1].removeprefix(deploy.HOST + " ") for cmd in calls[1:]] == [
        "prepare " + SHA,
        "auth",
        "start",
        "status",
        "backup",
    ]
