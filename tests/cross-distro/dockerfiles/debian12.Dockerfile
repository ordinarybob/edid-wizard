FROM docker.io/library/debian:12
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 python3-pip initramfs-tools linux-image-amd64 zstd lz4
WORKDIR /probe
COPY . .
RUN python3 -m pip install --no-index --no-deps --no-cache-dir --target /opt/installed *.whl
ENV PYTHONPATH=/opt/installed PATH="/opt/installed/bin:${PATH}"
RUN edid-wizard --version
