FROM docker.io/library/alpine:3.23
# The negative control has no boot manager or initramfs builder.
RUN apk add --no-cache python3 py3-pip
WORKDIR /probe
COPY . .
RUN python3 -m pip install --no-index --no-deps --no-cache-dir --target /opt/installed *.whl
ENV PYTHONPATH=/opt/installed PATH="/opt/installed/bin:${PATH}"
RUN edid-wizard --version
