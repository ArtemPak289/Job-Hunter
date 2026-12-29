FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/app/data/job_radar.db TG_SESSION_NAME=/app/data/tg_userbot PROFILE_PATH=/app/data/profile.md
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=secret,id=ca if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi && pip install --no-cache-dir --require-hashes -r requirements.txt && useradd -u 10001 -m hunter && mkdir data && chown hunter data
COPY src src
COPY scripts/auth_tg.py scripts/
COPY filters.yaml ./
RUN chmod -R a+rX src scripts filters.yaml
USER hunter
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s CMD ["python","-m","src.health"]
CMD ["python","-m","src.main"]
