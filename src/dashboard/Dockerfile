FROM node:22.13.1-slim AS build
WORKDIR /app
COPY src/dashboard/package.json src/dashboard/package-lock.json ./
RUN npm ci
COPY src/dashboard ./
RUN npm run build

FROM nginx:1.27.3-alpine
COPY src/dashboard/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
