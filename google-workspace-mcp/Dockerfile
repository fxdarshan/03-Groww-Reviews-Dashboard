# Google Workspace MCP server, hosted mode (Railway). See Docs/deployment-plan.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Only the application code. Secrets come from Railway variables, never from files.
COPY server.py http_server.py google_auth.py gmail_service.py docs_service.py errors.py ./

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["python", "server.py", "--http"]
