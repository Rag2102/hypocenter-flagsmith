FROM python:3.12-slim
WORKDIR /shop
RUN pip install --no-cache-dir "flagsmith==6.6.0" "prometheus_client==0.21.1"
COPY app.py shopper.py ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "app.py"]
