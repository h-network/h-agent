# Clean Debian container for the h-agent install test. Build from the
# repository root:  docker build -f h-app/test/clean-container/Dockerfile -t h-agent-clean .
# Only stdlib Python, jq, make and bash are present: no Redis, no vendor CLI.
FROM debian:stable-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash make jq python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home tester
COPY Makefile /src/
COPY h-app /src/h-app
COPY examples/telegram/*.mjs /src/examples/telegram/
COPY sdk/package.json sdk/package-lock.json sdk/tsconfig.json /src/sdk/
COPY sdk/src/*.ts /src/sdk/src/
RUN chown -R tester /src
USER tester
ENV H_AGENT_CHECKOUT=/src
WORKDIR /tmp
ENTRYPOINT ["/src/h-app/test/clean-container/clean-container-test"]
