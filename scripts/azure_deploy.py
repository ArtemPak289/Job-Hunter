"""Deploy the single worker from a trusted Mac to Azure for Students."""

import argparse
import ipaddress
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from dotenv import set_key
from pydantic import ValidationError

from infra.azure import backup, release
from src.config import PROJECT_ROOT, Settings, load_settings
from src.filters import VacancyFilter
from src.main import worker_lock

INFRA = PROJECT_ROOT / "infra" / "azure"
GROUP = "rg-job-hunter"
SKU = "Standard_B1s"
HOST = "sudo -n /opt/job-hunter/host.sh"
SETTINGS = {
    "bot_token",
    "my_chat_id",
    "tg_api_id",
    "tg_api_hash",
    "tg_folder_name",
    "tg_channels",
    "tg_backfill",
    "app_timezone",
    "candidate_countries",
    "candidate_cities",
    "allow_relocation",
    "vacancy_max_age_hours",
    "letter_max_words",
    "weights",
    "request_timeout",
    "hh_enabled",
    "icloud_enabled",
}


def az(*args: str) -> Any:
    result = subprocess.run(
        ["az", *args, "--only-show-errors", "--output", "json"],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    return json.loads(result.stdout)


def student_subscription() -> str:
    account = az("account", "show")
    if account.get("environmentName") != "AzureCloud":
        raise SystemExit(
            "Select your Azure for Students account in the public Azure cloud."
        )
    sub = str(UUID(account["id"]))
    data = az(
        "rest",
        "--method",
        "get",
        "--url",
        f"https://management.azure.com/subscriptions/{sub}?api-version=2022-12-01",
        "--subscription",
        sub,
    )
    policy = data.get("subscriptionPolicies") or {}
    if (
        data.get("state") != "Enabled"
        or data.get("subscriptionId") != sub
        or not re.fullmatch(
            r"AzureForStudents(?:_\d{4}-\d{2}-\d{2})?", str(policy.get("quotaId")), re.I
        )
        or str(policy.get("spendingLimit")).lower() != "on"
    ):
        raise SystemExit(
            "Stopped. Azure must confirm an enabled Azure for Students subscription with spending limit On. Check Subscriptions in the portal. Never disable the limit."
        )
    print(f"Azure for Students …{sub[-6:]} · spending limit On")
    return sub


def group_start(sub: str, location: str) -> str | None:
    args = ["--name", GROUP, "--subscription", sub]
    if az("group", "exists", *args) is False:
        return None
    group = az("group", "show", *args)
    tags = group.get("tags") or {}
    start = str(tags.get("budgetStart"))
    if (
        tags.get("managedBy") != "JobHunter"
        or group.get("location") != location
        or not re.fullmatch(r"\d{4}-\d{2}-01T00:00:00Z", start)
    ):
        raise SystemExit(
            f"Existing {GROUP} has a different region or owner. Check the group before proceeding."
        )
    return start


def check_region(sub: str, location: str) -> None:
    if not re.fullmatch("[a-z0-9]{2,40}", location):
        raise SystemExit("Use a region code such as westeurope.")
    skus = az(
        "vm",
        "list-skus",
        "--location",
        location,
        "--resource-type",
        "virtualMachines",
        "--size",
        SKU,
        "--subscription",
        sub,
    )
    if not any(row["name"] == SKU and row.get("restrictions") == [] for row in skus):
        raise SystemExit(
            f"{SKU} unavailable. Select an allowed --location. No automatic size upgrade."
        )


def public_ip(address: str) -> str:
    ip = ipaddress.IPv4Address(address.strip())
    if not ip.is_global or ip.is_multicast:
        raise SystemExit("A single public IPv4 address is required.")
    return str(ip)


def local_release() -> str:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=PROJECT_ROOT, text=True
        ).strip()

    sha = git("rev-parse", "HEAD")
    main = git(
        "ls-remote",
        "--exit-code",
        f"https://github.com/{release.REPO}.git",
        "refs/heads/main",
    )
    if main.split()[0] != sha or git(
        "status", "--porcelain", "--", "infra/azure", "scripts/azure_deploy.py"
    ):
        raise SystemExit(
            "Update to the merged main branch and review local deployment file changes."
        )
    if not release.verified(sha):
        raise SystemExit(
            "Wait for successful GitHub Actions push checks on this main commit."
        )
    return sha


def runtime(c: Settings, path: Path) -> None:
    if not c.bot_token or not (c.tg_enabled or c.icloud_enabled or c.hh_enabled):
        raise SystemExit(
            "Configure the private Telegram bot and at least one cloud source in .env."
        )
    if c.apple_mail_enabled or c.alert_dir:
        raise SystemExit(
            "Disable APPLE_MAIL_ENABLED and clear ALERT_DIR. Use scripts.connect_sources --icloud for LinkedIn."
        )
    if (
        not c.resolved_profile_path.is_file()
        or not c.resolved_profile_path.stat().st_size
    ):
        raise SystemExit("Missing candidate profile. Check PROFILE_PATH.")
    VacancyFilter.from_yaml(c.resolved_filters_path)
    fields = SETTINGS.copy()
    if c.hh_enabled:
        fields.update(
            [
                "hh_user_agent",
                "hh_token",
                "hh_pages",
                "hh_poll_interval_minutes",
                "hh_area_id",
            ]
        )
    if c.icloud_enabled:
        fields.update(["icloud_user", "icloud_app_password"])
    values = c.model_dump(mode="json", include=fields, exclude_none=True)
    values.update(
        app_mode="assist",
        dry_run=True,
        auto_apply_enabled=False,
        llm_provider="none",
        translate_uz_with_llm=False,
    )
    path.touch(mode=0o600, exist_ok=False)
    for key, value in sorted(values.items()):
        text = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        if any(char in text for char in ("\n", "\r", "\0", "$" + "{", "\\")):
            raise SystemExit(f"Unsupported characters in {key.upper()}.")
        set_key(path, key.upper(), text, quote_mode="always")


def package(c: Settings, work: Path, account: str) -> Path:
    if not re.fullmatch("jh[a-z0-9]{13}", account):
        raise SystemExit("Unexpected storage account.")
    account_file = work / "account"
    account_file.write_text(account)
    archive = work / "install.tar"
    with tarfile.open(archive, "w", dereference=True) as tar:
        for name in (
            "host.sh",
            "compose.yaml",
            "backup.py",
            "release.py",
            "job-hunter@.service",
            "job-hunter-notice@.service",
            "job-hunter-backup.timer",
            "job-hunter-update.timer",
            "job-hunter-health.timer",
        ):
            tar.add(INFRA / name, name, recursive=False)
        tar.add(account_file, "account")
        tar.add(work / "runtime.env", "runtime.env")
        tar.add(c.resolved_profile_path, "profile.md", recursive=False)
        tar.add(c.resolved_filters_path, "filters.yaml", recursive=False)
        if (work / "job_radar.db").is_file():
            tar.add(work / "job_radar.db", "job_radar.db")
    return archive


def admin_key(sub: str) -> Path:
    key = Path.home() / ".ssh" / f"job-hunter-{sub}"
    key.parent.mkdir(mode=0o700, exist_ok=True)
    if not key.exists():
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "rsa", "-b", "3072", "-N", "", "-f", str(key)],
            check=True,
        )
    if key.is_symlink() or key.stat().st_mode & 0o077:
        raise SystemExit("Check private SSH key ownership and permissions (600).")
    return key


def provision(
    sub: str, location: str, start: str | None, email: str, ip: str, key: Path
) -> dict:
    public_key = subprocess.check_output(
        ["ssh-keygen", "-y", "-f", str(key)], text=True
    )
    args = ["--subscription", sub]
    if start is None:
        start = datetime.now(UTC).strftime("%Y-%m-01T00:00:00Z")
        az(
            "group",
            "create",
            "--name",
            GROUP,
            "--location",
            location,
            "--tags",
            "managedBy=JobHunter",
            f"budgetStart={start}",
            *args,
        )

    def apply(name: str, *params: str) -> dict:
        print(f"Deploying {name} in {GROUP}…", flush=True)
        result = az(
            "deployment",
            "group",
            "create",
            "--resource-group",
            GROUP,
            "--name",
            name,
            "--template-file",
            str(INFRA / f"{name}.bicep"),
            *args,
            "--parameters",
            f"alertEmail={email}",
            *params,
        )
        state = result["properties"]
        if state["provisioningState"] != "Succeeded":
            raise SystemExit(f"Review {name} in Azure Deployments.")
        return state.get("outputs") or {}

    apply("budget", f"startDate={start}")
    return apply(
        "main", f"adminIp={ip}", "adminPublicKey=" + " ".join(public_key.split()[:2])
    )


def ssh_command(sub: str, address: str, key: Path) -> list[str]:
    address = public_ip(address)
    result = az(
        "vm",
        "run-command",
        "invoke",
        "-g",
        GROUP,
        "-n",
        "job-hunter",
        "--subscription",
        sub,
        "--command-id",
        "RunShellScript",
        "--scripts",
        "cat /etc/ssh/ssh_host_ed25519_key.pub",
    )
    message = "\n".join(entry["message"] for entry in result["value"])
    match = re.search(r"(?m)^ssh-ed25519 [A-Za-z0-9+/=]{60,100}(?=\s|$)", message)
    if not match:
        raise SystemExit("Azure did not confirm the VM host key. Transfer cancelled.")
    known = key.with_suffix(".known_hosts")
    entry = f"{address} {match[0]}\n"
    if known.exists() and known.read_text().split()[1:] != entry.split()[1:]:
        raise SystemExit(
            "VM host key has changed. Verify the VM before replacing the pinned key."
        )
    known.write_text(entry)
    return [
        "ssh",
        "-F",
        "/dev/null",
        "-i",
        str(key),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "ConnectTimeout=20",
        "-o",
        "ConnectionAttempts=3",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        f"hunteradmin@{address}",
    ]


def launch(c: Settings, sha: str, ssh: list[str], archive: Path) -> None:
    install = "sudo -n bash -c " + shlex.quote((INFRA / "install.sh").read_text())
    print("Installing over verified SSH. Waiting for Ubuntu and Docker…", flush=True)
    with archive.open("rb") as stream:
        subprocess.run([*ssh, install], stdin=stream, check=True)
    subprocess.run([*ssh, f"{HOST} prepare {sha}"], check=True)
    if c.tg_enabled:
        subprocess.run([ssh[0], "-t", *ssh[1:], f"{HOST} auth"], check=True)
    for action in ("start", "status", "backup"):
        subprocess.run([*ssh, f"{HOST} {action}"], check=True)
    print(
        "Worker healthy. First database backup confirmed. Check /sources and /status in Telegram."
    )


def status(sub: str) -> None:
    # Avoid requiring the original public IP or a transfer of local settings.
    result = az(
        "vm",
        "run-command",
        "invoke",
        "-g",
        GROUP,
        "-n",
        "job-hunter",
        "--subscription",
        sub,
        "--command-id",
        "RunShellScript",
        "--scripts",
        "/opt/job-hunter/host.sh status && echo JOB_HUNTER_OK",
    )
    output = "\n".join(entry["message"] for entry in result["value"])
    print(output)
    if "JOB_HUNTER_OK" not in output.splitlines():
        raise SystemExit("Worker health check failed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--plan", action="store_true", help="read-only Azure and configuration checks"
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="check the existing VM through Azure Run Command",
    )
    mode.add_argument(
        "--deploy",
        action="store_true",
        help="create or update resources using student credit",
    )
    parser.add_argument(
        "--admin-ip", help="public IPv4 allowed to SSH (default via api.ipify.org)"
    )
    parser.add_argument("--location", default="westeurope")
    args = parser.parse_args()
    os.umask(0o077)
    if not shutil.which("az"):
        raise SystemExit(
            "Install Azure CLI (brew install azure-cli), then run az login."
        )
    sub = student_subscription()
    if args.status:
        status(sub)
        return
    check_region(sub, args.location)
    start = group_start(sub, args.location)
    ip = public_ip(
        args.admin_ip
        or subprocess.check_output(
            ["curl", "-4fsS", "--max-time", "15", "https://api.ipify.org"], text=True
        )
    )
    if not (PROJECT_ROOT / ".env").is_file():
        raise SystemExit("Run from the configured Mac checkout with a private .env.")
    c = load_settings()
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        runtime(c, work / "runtime.env")
        print(
            f"{GROUP} · {args.location} · {SKU} · 32 GB disk · static IPv4 · Blob backups"
        )
        print(
            f"Telegram reader={c.tg_enabled} HH={c.hh_enabled} iCloud={c.icloud_enabled} · manual applications · LLM off"
        )
        print(
            "Resources may use student credit. Monthly alert at 8 billing units is not a cap."
        )
        if args.plan:
            print(
                "No Azure changes. Deployment also requires a stopped Mac worker and successful main CI."
            )
            return
        sha = local_release()
        email = input("Azure budget and VM alerts email: ").strip()
        if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
            raise SystemExit("Invalid alert email.")
        with worker_lock(c.resolved_db_path.resolve()):
            if c.resolved_db_path.exists():
                backup.snapshot(c.resolved_db_path, work / "job_radar.db")
            key = admin_key(sub)
            print(
                f"After this point, check {GROUP} even if setup fails. Resources can consume credit.",
                flush=True,
            )
            outputs = provision(sub, args.location, start, email, ip, key)
            ssh = ssh_command(sub, outputs["address"]["value"], key)
            archive = package(c, work, outputs["backupAccount"]["value"])
            launch(c, sha, ssh, archive)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"{exc.cmd[0]} failed ({exc.returncode}). Review the error above and docs/AZURE.md."
        ) from None
    except (
        ValidationError,
        ValueError,
        OSError,
        sqlite3.Error,
        KeyError,
        RuntimeError,
    ) as exc:
        raise SystemExit(
            f"Stopped ({type(exc).__name__}). Check .env, local worker, network and Azure settings in docs/AZURE.md."
        ) from None
