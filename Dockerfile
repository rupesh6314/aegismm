# Multi-stage Standalone Production Container (Python Quant Core + Node.js Gateway + Dashboard)
FROM node:22.13.1-slim AS node-runtime

FROM node-runtime AS gateway-build
WORKDIR /app/gateway
COPY src/gateway/package.json src/gateway/package-lock.json ./
RUN npm ci
COPY src/gateway/tsconfig.json ./
COPY src/gateway/src ./src
RUN npm run build && cp src/db/schema.sql dist/db/schema.sql && cp -r src/db/migrations dist/db/migrations

FROM node-runtime AS gateway-prod
WORKDIR /app/gateway
COPY src/gateway/package.json src/gateway/package-lock.json ./
RUN npm ci --omit=dev

FROM node-runtime AS dashboard-build
WORKDIR /app/dashboard
COPY src/dashboard/package.json src/dashboard/package-lock.json ./
RUN npm ci
COPY src/dashboard ./
RUN npm run build

FROM python:3.10.15-slim AS runtime
WORKDIR /app
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY src/quant-engine/pyproject.toml src/quant-engine/requirements.lock ./quant-engine/
RUN pip install --no-cache-dir -r ./quant-engine/requirements.lock
COPY --from=gateway-prod /app/gateway/node_modules ./gateway/node_modules
COPY --from=gateway-build /app/gateway/dist ./gateway/dist
COPY --from=dashboard-build /app/dashboard/dist ./dashboard/dist
COPY src/quant-engine/app ./quant-engine/app
COPY aegis.env instruments.json ./

ENV NODE_ENV=production \
    PYTHONUNBUFFERED=1 \
    PORT=8090 \
    QUANT_HOST=127.0.0.1 \
    QUANT_PORT=8001 \
    QUANT_WS_URL=ws://127.0.0.1:8001/ws/stream \
    QUANT_HTTP_URL=http://127.0.0.1:8001 \
    AEGIS_STRATEGY_PROFILE=phase3_adaptive

EXPOSE 8090
CMD ["sh", "-c", "export AEGIS_ADMIN_TOKEN=\"${AEGIS_ADMIN_TOKEN:-$(python -c 'import secrets; print(secrets.token_hex(24))')}\"; cd /app/quant-engine && uvicorn app.main:app --host 127.0.0.1 --port 8001 & QUANT_PID=$!; cd /app && node /app/gateway/dist/index.js & GW_PID=$!; wait \"$QUANT_PID\" \"$GW_PID\""]
