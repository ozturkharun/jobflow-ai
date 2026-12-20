FROM mcr.microsoft.com/playwright/python:v1.58.0-noble

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99

RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb \
    x11vnc \
    novnc \
    websockify \
    fluxbox \
    fonts-noto-core \
    fonts-noto-color-emoji \
    fonts-dejavu-core \
    libreoffice-writer-nogui \
    fonts-liberation \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir --ignore-installed typing-extensions -e ".[dev]" \
    && playwright install chromium

# Copy remaining project files
COPY . .
RUN chmod +x /app/docker/entrypoint.sh \
    && mkdir -p /app/data /app/browser_profile /app/output \
    && printf '<!doctype html><html><head><meta http-equiv="refresh" content="0; url=vnc.html?resize=scale&autoconnect=1"></head><body></body></html>\n' > /usr/share/novnc/index.html

EXPOSE 8000 6080

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["sleep", "infinity"]
