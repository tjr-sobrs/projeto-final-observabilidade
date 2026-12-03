FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY obs.py storefront.py catalog.py ./

EXPOSE 8000

# O modulo e sobrescrito por cada servico no compose.yaml
CMD ["uvicorn", "storefront:app", "--host", "0.0.0.0", "--port", "8000"]
