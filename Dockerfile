FROM python:3.12-slim
WORKDIR /app
# git: the secrets guard's tests (tests/test_hooks.py) run it in throwaway repositories
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY config/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY faultline ./faultline
COPY web ./web
COPY tests ./tests
COPY scripts ./scripts
# the Results page reads its numbers from these, and tests check the pages against them
COPY docs ./docs
# the README links the server setup; the link test checks it exists
COPY deploy ./deploy
COPY README.md ./
EXPOSE 8090
CMD ["uvicorn", "faultline.api:app", "--host", "0.0.0.0", "--port", "8090"]
