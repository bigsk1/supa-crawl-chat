# API image (FastAPI + crawler/chat workers). Build context: repo root.
FROM python:3.13.18-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# All Python deps ship manylinux wheels (psycopg2-binary, numpy, pandas, tiktoken),
# so no compiler toolchain is needed in the image.
# Set INSTALL_EXPLORER=true to add the Streamlit explorer's deps (compose "explorer" profile).
ARG INSTALL_EXPLORER=false

COPY requirements.txt ./requirements.txt
COPY supabase_explorer/requirements.txt ./explorer-requirements.txt
RUN python -m pip install --upgrade "pip>=26.2.2" "certifi>=2026.10.19" setuptools wheel \
    && pip install -r requirements.txt \
    && if [ "$INSTALL_EXPLORER" = "true" ]; then pip install -r explorer-requirements.txt; fi

COPY . .

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/log \
    && chown -R app:app /app/log
USER app

EXPOSE 8001 8501

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/api/health', timeout=5).read()"

# No --forwarded-allow-ips: uvicorn then trusts X-Forwarded-* only from 127.0.0.1, so a client
# cannot spoof its address (API auth trusts loopback). See SUPA_API_TRUST_FORWARDED for proxies.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8001"]
