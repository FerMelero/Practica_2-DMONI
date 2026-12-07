# Contexto de build: app/ (para poder copiar common/smartobs.py, compartido por los servicios)
FROM python:3.12-slim

# Evita .pyc y buffer en logs
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /code

# Primero requirements: aprovecha la cache de capas si el codigo cambia pero las dependencias no
COPY gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && opentelemetry-bootstrap -a requirements > otel-requirements.txt \
 && pip install --no-cache-dir -r otel-requirements.txt

COPY common/smartobs.py ./smartobs.py
COPY gateway/main.py ./main.py

# Usuario no root
RUN useradd --create-home appuser && chown -R appuser /code
USER appuser

EXPOSE 8080

# opentelemetry-instrument = instrumentacion automatica (FastAPI, httpx, psycopg).
# Se configura con OTEL_SERVICE_NAME, OTEL_EXPORTER_OTLP_ENDPOINT, OTEL_TRACES_SAMPLER...
CMD ["opentelemetry-instrument", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
