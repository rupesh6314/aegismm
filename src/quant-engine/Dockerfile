FROM python:3.10.15-slim
WORKDIR /app
COPY src/quant-engine/pyproject.toml src/quant-engine/requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY aegis.env instruments.json ./
COPY src/quant-engine/app ./app
EXPOSE 8001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
