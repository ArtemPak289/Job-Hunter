# Deployment

## Local macOS or Linux
Use Python 3.12+, SQLite 3.38+ with JSON support, tzdata and uv. Follow the README quick start. Run a single worker. Configure optional sources using [INTEGRATIONS](INTEGRATIONS.md). Use a private local disk and a dedicated OS account. Never share the same database between the native worker and Docker.

## Linux VPS with Docker Compose 2.24+
From the repository root, review profile.md, create .env with restricted permissions, and enable only authorized integrations. The image excludes candidate profiles. Seed a new volume with a reviewed copy. The command preserves an existing nonempty profile.

```sh
test -e .env || (umask 077 && cp .env.example .env)
chmod 600 .env
docker compose config -q
docker compose build
docker compose run --rm -T hunter sh -c 'umask 077; test -s data/profile.md || cat > data/profile.md' <profile.md
# Only if the personal reader is enabled, before starting the worker
# docker compose run --rm hunter python -m scripts.auth_tg
docker compose up -d --wait --wait-timeout 90
docker compose exec -T hunter python -m src.health
docker compose logs --tail 30
docker compose stop
```

Leave the service running by omitting the last command. The named jobs volume holds /app/data, including SQLite, profile and optional Telethon session. For mail, set ALERT_DIR=/app/data/alerts, create that directory as hunter and copy authorized messages there or mount a readable directory read-only with a local override. No inbound ports are needed. Keep the volume across upgrades. Back up, rebuild, start and verify health. The image uses UID 10001. Restart policy handles process exits. Monitor health separately.

## Cloud proxy
If the build host uses an organizational CA, supply the trusted system bundle as a transient BuildKit secret. This instance required the following variant. The tag assumes the default job-hunter Compose project. Use the same project name for the volume.

```sh
docker build --secret id=ca,src=/etc/ssl/certs/ca-certificates.crt -t job-hunter-hunter .
docker compose up -d --no-build --wait --wait-timeout 90
```

Seed the profile as above between building and starting. Do not turn off certificate verification. External runtime integrations also require normal network access and a trusted certificate chain.

## Source activation and hosting
Use [the connection guide](CONNECT_RU.md) on macOS. For Docker, supply HH_ENABLED, HH_USER_AGENT, optional HH_TOKEN and ICLOUD_ENABLED, ICLOUD_USER, ICLOUD_APP_PASSWORD through the protected environment. Keep APPLE_MAIL_ENABLED=false in Linux. The interactive setup and launch agent are native utilities. No incoming HTTP service exists. A host must support continuous background execution, a persistent writable volume, outbound HTTPS, Telegram connectivity and IMAPS for iCloud. No third-party hosting plan or trial has been activated. A local launch agent runs only in a logged-in, awake macOS session.

## Azure for Students
Use the [Mac launcher and recovery guide](AZURE.md) for a dedicated Azure VM. Run `--plan` first. The VM pulls only a successfully checked public main SHA. The local deployment transfers runtime settings and an optional initial snapshot separately. Leave the Mac worker off after deployment. Azure credit can run out.
