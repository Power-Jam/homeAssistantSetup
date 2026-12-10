# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${PYTHON_IMAGE} AS python-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1

FROM python-base AS build-base
WORKDIR /build
RUN python -m pip install --no-cache-dir setuptools==84.2.1

FROM build-base AS app-builder
COPY pyproject.toml ./
COPY src ./src
RUN python -m pip wheel --no-cache-dir --no-build-isolation --no-deps --wheel-dir /wheels .

FROM python-base AS mock
COPY --from=app-builder /wheels /wheels
RUN python -m pip install --no-cache-dir --no-deps /wheels/*.whl \
    && rm -rf /wheels \
    && groupadd --gid 10001 gateway \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /run/lora-gateway gateway \
    && mkdir -p /run/lora-gateway /var/lib/lora-gateway \
    && chown 10001:10001 /run/lora-gateway /var/lib/lora-gateway
USER 10001:10001
# lgpio 0.2.2.0 creates .lgd-nfy* FIFOs in its current directory at import time.
WORKDIR /run/lora-gateway
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-m", "lora_gateway.healthcheck"]
ENTRYPOINT ["python", "-m", "lora_gateway"]
CMD ["run"]

FROM mock AS test
COPY tests /opt/tests
ENTRYPOINT ["python", "-m", "unittest", "discover", "-s", "/opt/tests", "-t", "/opt", "-v"]
CMD []

FROM build-base AS hardware-builder
USER root
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends build-essential swig \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock ./
# PYPI=1 compiles the bundled lgpio C library; without it setup.py needs liblgpio.
RUN PYPI=1 python -m pip wheel --no-cache-dir --no-build-isolation --no-deps \
    --no-binary=:all: --require-hashes --wheel-dir /hardware-wheels -r requirements.lock

FROM mock AS hardware
USER root
COPY --from=hardware-builder /hardware-wheels /hardware-wheels
RUN python -m pip install --no-cache-dir --no-deps /hardware-wheels/*.whl \
    && rm -rf /hardware-wheels
USER 10001:10001
RUN python -c "import spidev, lgpio; print('Hardware dependency import OK')"
