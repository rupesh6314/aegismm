FROM node:22.13.1-slim AS build
WORKDIR /app
COPY src/gateway/package.json src/gateway/package-lock.json ./
RUN npm ci
COPY src/gateway/tsconfig.json ./
COPY src/gateway/src ./src
RUN npm run build && cp src/db/schema.sql dist/db/schema.sql && cp -r src/db/migrations dist/db/migrations

FROM node:22.13.1-slim
WORKDIR /app
ENV NODE_ENV=production
COPY src/gateway/package.json src/gateway/package-lock.json ./
RUN npm ci --omit=dev
COPY aegis.env instruments.json ./
COPY --from=build /app/dist ./dist
EXPOSE 8090
CMD ["node", "dist/index.js"]
