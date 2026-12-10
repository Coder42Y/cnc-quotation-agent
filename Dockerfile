FROM python:3.11-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY sample_inputs ./sample_inputs
COPY src/quotation_agent ./src/quotation_agent
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 agent
WORKDIR /home/agent
USER agent

FROM base AS gateway
EXPOSE 8000
CMD ["uvicorn", "quotation_agent.gateway_server:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS runtime
EXPOSE 8080
CMD ["uvicorn", "quotation_agent.runtime_app:app", "--host", "0.0.0.0", "--port", "8080"]
