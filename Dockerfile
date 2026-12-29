# ai-crypto-trader: forward paper/live sessions (ADR-023). Build: docker compose build
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    TRADER_DATA_DIR=/app/data \
    TRADER_CONFIGS_DIR=/app/configs \
    TRADER_IN_CONTAINER=1

RUN pip install --no-cache-dir "uv>=0.5,<1" && useradd --create-home --uid 1000 trader
WORKDIR /app

# Dependencies first (cached layer), then the code. pyproject.toml names README.md and LICENSE
# as package metadata, so both must be present before `uv sync` builds the project.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev
COPY schemas ./schemas
COPY experiments ./experiments
COPY scripts ./scripts

# configs/ and data/ are mounted from the host (see docker-compose.yml), so the owner edits
# configuration on the server and state survives image rebuilds. API keys come from .env.
RUN mkdir -p /app/data /app/configs && chown -R trader:trader /app
USER trader

# ADR-105: the commit the bots stamp on their events. Last, so a new value reuses every layer.
ARG TRADER_COMMIT=unknown
ENV TRADER_COMMIT=${TRADER_COMMIT}

ENTRYPOINT ["/app/.venv/bin/trader"]
CMD ["version"]
