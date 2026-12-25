# AG-UI FastAPI backend for CopilotKit (see README). For the legacy ADK web UI, use Dockerfile.adk-web.
# Cloud Run: gcloud run deploy --source . (from repo root)
FROM python:3.14-slim

WORKDIR /app

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update -y && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -LsSf https://astral.sh/uv/install.sh | sh && mv /root/.local/bin/uv /usr/local/bin/ \
    && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY src ./src

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uv run uvicorn src.agents.MasterMechanicalAgent.ag_ui_app:app --host 0.0.0.0 --port ${PORT}"]
