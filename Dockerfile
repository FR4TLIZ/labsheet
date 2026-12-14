# labsheet demo image: review UI, extraction, generator and evaluation.
FROM python:3.12-slim-bookworm

# Tesseract with Polish data (OCR), Pango and fonts (WeasyPrint, for the synthetic data generator).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-pol \
        libpango-1.0-0 libpangoft2-1.0-0 \
        fonts-dejavu-core fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY labsheet ./labsheet
COPY config.yaml ./
COPY data/analytes.yaml data/analytes.yaml
COPY data/examples data/examples
RUN uv sync --frozen --no-dev && rm /usr/local/bin/uv

# Unprivileged user; only the work, data and report directories are writable (see compose.yaml).
# The audit log lives in the work volume.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin labsheet \
    && mkdir -p data/work data/synthetic reports \
    && chown labsheet data/work data/synthetic reports \
    && ln -s data/work/audit.jsonl audit.jsonl
USER labsheet
ENV PATH="/app/.venv/bin:$PATH" HOME=/tmp

EXPOSE 8000
# Inside the container the server must listen on all interfaces; compose publishes it on the
# host's loopback only.
CMD ["labsheet", "serve", "--host", "0.0.0.0", "--port", "8000"]
