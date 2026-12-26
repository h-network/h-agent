# Linux amd64 sandbox image. Build on the infrastructure side.
FROM ghcr.io/h-network/base@sha256:5ff6c47f83e7c4f7f65e3a9948623067cc31a6c102f3462406f078b4ec4e91f8
COPY h-app/ /home/ubuntu/.local/bin/
USER ubuntu
WORKDIR /workspace
RUN git init -q
