FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-deu tesseract-ocr-fra tesseract-ocr-nld \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml README.md ./
COPY invoiceiq ./invoiceiq
RUN uv pip install --system --no-cache .
EXPOSE 8000 9100
CMD ["invoiceiq", "serve"]
