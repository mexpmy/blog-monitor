FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8088

# Healthcheck for orchestrators (uses the new /health JSON endpoint)
HEALTHCHECK --interval=30s --timeout=5s --start-period=8s --retries=3 \
  CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8088/health', timeout=4); sys.exit(0 if r.status==200 else 1)" || exit 1

LABEL org.opencontainers.image.title="blog-monitor" \
      org.opencontainers.image.description="Professional homelab observability dashboard for blog-api + PocketBase" \
      org.opencontainers.image.version="1.3.0"

CMD ["python", "app/main.py"]
