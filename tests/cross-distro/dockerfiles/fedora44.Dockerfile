FROM registry.fedoraproject.org/fedora:44
RUN dnf install -y python3 python3-pip dracut kernel-core kernel-modules-core zstd lz4
WORKDIR /probe
COPY . .
RUN python3 -m pip install --no-index --no-deps --no-cache-dir --target /opt/installed *.whl
ENV PYTHONPATH=/opt/installed PATH="/opt/installed/bin:${PATH}"
RUN edid-wizard --version
