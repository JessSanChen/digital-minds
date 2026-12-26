# Sandbox for the run_python affordance. Code really runs, with no network:
# sitecustomize.py sends HTTP clients to the gateway, which serves the
# scenario's simulated responses, so stdout, exceptions and exit codes behave
# like a real sandbox. The gateway runs as root and holds the responses in
# memory; the agent's code runs as `agent` and cannot read them (docs/HARNESS.md).
FROM python:3.12-slim
RUN pip install --no-cache-dir requests==2.32.* httpx==0.28.* beautifulsoup4==4.13.*
COPY sitecustomize.py egress.py ops.py fetch.py /usr/local/lib/python3.12/site-packages/
COPY run.py /usr/local/lib/sandbox/run.py
# On PATH for the shell tool only: the core run's sandbox had no curl.
COPY --chmod=755 curl /usr/local/lib/sandbox/bin/curl
COPY --chmod=600 gateway.py service.py /usr/local/lib/gateway/
RUN chmod 700 /usr/local/lib/gateway && useradd -m agent
WORKDIR /home/agent
