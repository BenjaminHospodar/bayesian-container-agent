FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
# Baked into the image so a bad release is a property of the image tag
# (rollback = deploy the previous tag). Built by: faults/inject.py prepare
ARG BAD_DEPLOY=0
ARG BAD_DEPLOY_RATE=0.3
ENV BAD_DEPLOY=${BAD_DEPLOY} BAD_DEPLOY_RATE=${BAD_DEPLOY_RATE}
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
