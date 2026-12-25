# The shared backend service that both frontends call.
FROM python:3.12-slim

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

WORKDIR /app
COPY main.py /app/main.py

ENV PORT=9000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 9000
ENTRYPOINT ["python3", "/app/main.py"]
