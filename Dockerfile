FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=10000 \
    CLOUD_MODE=1 \
    CLOUD_SYNC_MODE=1 \
    GITHUB_REPO=lV97-l/deal-hunter

RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements-web.txt /app/requirements-web.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /app/requirements-web.txt

COPY config.yaml /app/config.yaml
COPY core/__init__.py /app/core/__init__.py
COPY core/models.py /app/core/models.py
COPY core/filters.py /app/core/filters.py
COPY web /app/web

RUN mkdir -p /app/data && chown -R user:user /app

USER user
EXPOSE 10000

CMD ["python", "-m", "web.app"]
