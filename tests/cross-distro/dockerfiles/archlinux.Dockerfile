FROM docker.io/library/archlinux:latest
# A detached signature can time out after the matching package has arrived.
# Retry only downloads on another Arch mirror. Install the full upgrade once.
RUN set -eu; \
    set -- python python-pip linux linux-headers mkinitcpio zstd lz4; \
    sed -i 's/^[[:space:]]*ParallelDownloads[[:space:]]*=.*/ParallelDownloads = 2/' /etc/pacman.conf; \
    failures=; \
    for mirror in losangeles frankfurt geo; do \
        printf 'Server = https://%s.mirror.pkgbuild.com/$repo/os/$arch\n' "$mirror" > /etc/pacman.d/mirrorlist; \
        if pacman -Syyuw --noconfirm --needed "$@"; then \
            exec pacman -Su --noconfirm --needed "$@"; \
        else \
            failures="$failures $mirror=$?"; \
        fi; \
    done; \
    printf 'pacman download exit codes by mirror%s\n' "$failures" >&2; \
    exit 1
WORKDIR /probe
COPY . .
RUN python3 -m pip install --no-index --no-deps --no-cache-dir --target /opt/installed *.whl
ENV PYTHONPATH=/opt/installed PATH="/opt/installed/bin:${PATH}"
RUN edid-wizard --version
