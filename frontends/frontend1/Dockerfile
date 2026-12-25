# Frontend server 1: a small web server written in Python (http.server is
# allowed for destination services; only the reverse proxy itself must avoid
# HTTP libraries).
FROM python:3.12-slim

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

WORKDIR /app
COPY frontend/frontend.py /app/frontend.py

ENV FRONTEND_NAME=frontend1 \
    BACKEND_URL=http://backend:9000 \
    PORT=80 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 80
ENTRYPOINT ["python3", "/app/frontend.py"]
