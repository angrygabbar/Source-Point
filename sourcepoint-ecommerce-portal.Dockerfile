# Builds a path-aware version of the Angular portals for the SourcePoint server.
FROM node:24-alpine AS build
WORKDIR /app
COPY modules/ecommerce-platform/frontend/package.json modules/ecommerce-platform/frontend/package-lock.json ./
RUN npm install --global npm@11.6.2
RUN npm ci --no-audit --no-fund
COPY modules/ecommerce-platform/frontend/ ./
ARG APP
ARG BASE_HREF
RUN test -n "$APP" && test -n "$BASE_HREF"
RUN npx ng build "$APP" --configuration production --base-href "$BASE_HREF"

FROM nginx/nginx-unprivileged:1.30.8-alpine3.24-slim
ARG APP
COPY --from=build /app/dist/${APP}/browser /usr/share/nginx/html
COPY modules/ecommerce-platform/frontend/nginx/default.conf /etc/nginx/conf.d/default.conf
USER 101
EXPOSE 8080
