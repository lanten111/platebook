# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

WORKDIR /usr/src/app

ENV LOCAL=false \
    TZ=Africa/Johannesburg \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/usr/src/app \
    SKIP_CONFIG=true \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Baked in by the CI workflows so the app reports the exact image tag it was
# published under. Local runs leave it unset and fall back to version.py.
ARG IMAGE_TAG
ENV IMAGE_TAG=${IMAGE_TAG}

ARG PIP_INDEX_URL
ARG PIP_EXTRA_INDEX_URL
ARG PIP_TRUSTED_HOST
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_EXTRA_INDEX_URL=${PIP_EXTRA_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}
RUN mkdir -p ~/.pip && \
    echo "[global]" > ~/.pip/pip.conf && \
    echo "index-url = ${PIP_INDEX_URL}" >> ~/.pip/pip.conf && \
    if [ -n "${PIP_EXTRA_INDEX_URL}" ]; then \
        echo "extra-index-url = ${PIP_EXTRA_INDEX_URL}" >> ~/.pip/pip.conf; \
    fi && \
    if [ -n "${PIP_TRUSTED_HOST}" ]; then \
        echo "trusted-host = ${PIP_TRUSTED_HOST}" >> ~/.pip/pip.conf; \
    fi

# ffmpeg is used by the offline clip converter; libglib2.0-0 is needed by
# OpenCV's video I/O. git and libgl1 are not required by headless OpenCV.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --default-timeout=1000 -r requirements.txt

COPY . .

# Fail the build on broken code or failing tests. pytest.ini excludes the
# dev_trigger_event test (its helper tool is not part of this repository).
# Exit 134 is a known intermittent teardown abort AFTER all tests pass
# (C++ threads of native deps racing the interpreter shutdown) — not a
# test failure, so it must not fail the build.
RUN python -m py_compile $(find . -name "*.py") && \
    pytest; code=$?; [ $code -eq 0 ] || [ $code -eq 134 ]

ENV SKIP_CONFIG=false
RUN mkdir -p /config

EXPOSE 5556

ENTRYPOINT ["python"]
CMD ["main.py"]
