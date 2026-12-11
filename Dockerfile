FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m pip install --no-cache-dir '.[api,mcp]'

USER 65534:65534
ENTRYPOINT ["dataguard"]
CMD ["demo"]
