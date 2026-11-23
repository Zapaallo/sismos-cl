# Servicio sismos-cl (API, SSE y webhooks). Imagen genérica, sin datos propios.
#   docker build -t sismos-cl .
#   docker run -p 127.0.0.1:8000:8000 -v sismos-datos:/datos sismos-cl
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY sismos_cl ./sismos_cl
RUN pip install ".[servicio]" \
 && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin sismos \
 && mkdir -p /datos && chown sismos:sismos /datos

ENV SISMOS_RUTA_DB=/datos/sismos.db \
    SISMOS_HOST=0.0.0.0 \
    SISMOS_PORT=8000

VOLUME ["/datos"]
USER sismos
EXPOSE 8000

# /salud responde 200 mientras el proceso vive (aunque una fuente esté caída).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('SISMOS_PORT', '8000') + '/salud', timeout=4)"]

CMD ["sismos-cl", "servir"]
