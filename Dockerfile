# The program, as the servers run it. Built once for each commit and used by dev and prod.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv
WORKDIR /app

# The dependencies first, so a change to the code does not install them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY settings ./settings
COPY claude-lock.json ai-team-lock.json register-lock.json ./
# A trial pair of agents, and once applied its lock, for simulate --lock trials/claude-lock.json.
COPY trials ./trials
RUN uv sync --frozen --no-dev

# The commit the image was built from. status prints it.
ARG COMMIT=unknown
ENV LABRADOR_COMMIT=$COMMIT PATH="/app/.venv/bin:$PATH"
# A library warns on every start that an extra it does not need is missing. Keep the logs clean of it.
ENV PYTHONWARNINGS="ignore:SOCKS support"

USER nobody
ENTRYPOINT ["labrador"]
