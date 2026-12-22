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
    gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 -s /bin/bash jobflow

WORKDIR /app

# Layer 1: Install Python dependencies only (cached unless pyproject.toml changes).
# Pin playwright==1.58.0 to match the base image's pre-installed Chromium in /ms-playwright.
COPY pyproject.toml ./
RUN python -c 'import tomllib; p=tomllib.load(open("pyproject.toml","rb"))["project"]; deps=[d for d in p["dependencies"]+p.get("optional-dependencies",{}).get("dev",[]) if not d.lower().startswith("playwright")]; open("/tmp/reqs.txt","w").write("\n".join(deps)+"\nplaywright==1.58.0\nsetuptools>=68.0\n")' \
    && pip install --no-cache-dir --ignore-installed typing-extensions -r /tmp/reqs.txt \
    && rm -f /tmp/reqs.txt

# Layer 2: Copy source code and install editable package without touching dependencies
COPY . .
RUN pip install --no-cache-dir --no-deps --no-build-isolation -e . \
    && chmod +x /app/docker/entrypoint.sh \
    && mkdir -p /app/data /app/browser_profile /app/output \
    && printf '<!doctype html><html><head><meta http-equiv="refresh" content="0; url=vnc.html?resize=scale&autoconnect=1"></head><body></body></html>\n' > /usr/share/novnc/index.html

EXPOSE 8000 6080

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["sleep", "infinity"]
