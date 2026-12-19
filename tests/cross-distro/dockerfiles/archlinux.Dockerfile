FROM docker.io/library/archlinux:latest
RUN pacman -Syu --noconfirm --needed python python-pip linux linux-headers mkinitcpio zstd lz4
WORKDIR /probe
COPY . .
RUN python3 -m pip install --no-index --no-deps --no-cache-dir --target /opt/installed *.whl
ENV PYTHONPATH=/opt/installed PATH="/opt/installed/bin:${PATH}"
RUN edid-wizard --version
