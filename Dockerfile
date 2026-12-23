# Образ для Hugging Face Spaces и других Docker-хостингов.
# На Render достаточно render.yaml — Dockerfile там не нужен.
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=7860

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 7860

CMD ["python", "bot.py"]
