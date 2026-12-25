# Frontend server 2: the second, clearly distinguishable destination server.
FROM python:3.12-slim

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

WORKDIR /app
COPY frontend/frontend.py /app/frontend.py

ENV FRONTEND_NAME=frontend2 \
    BACKEND_URL=http://backend:9000 \
    PORT=80 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 80
ENTRYPOINT ["python3", "/app/frontend.py"]
