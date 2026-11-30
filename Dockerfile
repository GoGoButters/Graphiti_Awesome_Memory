# Single image: web UI + REST API + MCP on one port.

FROM node:20-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend .
RUN npx tsc && npx vite build

FROM python:3.11-slim
WORKDIR /app
COPY backend/adapter/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/adapter/app ./app
COPY --from=ui /ui/dist ./static
ENV STATIC_DIR=/app/static PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
