# =============================================================================
# Custom Python reverse proxy image.
#
# Plain Linux base image (python:3.12-slim).  The proxy source is copied in;
# the configuration is bind-mounted at run time; PyYAML (config data format
# only) is installed with pip from requirements.txt.  No ready-made proxy
# image is used.
# =============================================================================
FROM python:3.12-slim

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app/config /app/logs \
    && chown -R app:app /app

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py ./
COPY reverseproxy ./reverseproxy

ENV CONFIG_PATH=/app/config/proxy.yaml \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8080 2222

# The configuration path comes from CONFIG_PATH (set in docker-compose.yml and
# defaulting to the mounted /app/config/proxy.yaml), so the same image can be
# pointed at another mounted configuration file without a rebuild.
ENTRYPOINT ["python3", "main.py"]
