# Same image as ~/docker/Dockerfile, without "RUN --mount" (not every builder supports it)
FROM python:3.11-slim-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
RUN pip wheel --no-cache-dir -w /wheels "gpiod>=2.2.2,<3" adafruit-blinka adafruit-circuitpython-rfm9x spidev

FROM python:3.11-slim-bookworm
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels /wheels/*.whl && rm -rf /wheels
WORKDIR /app
COPY forwarder.py start.sh ./
COPY web/ /app/web-template/
COPY devaddrs.json /app/devaddrs.seed.json
RUN chmod +x /app/start.sh
CMD ["/app/start.sh"]
