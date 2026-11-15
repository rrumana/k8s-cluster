FROM node:22-alpine3.20 AS frontend
WORKDIR /src
COPY source/package*.json ./
RUN npm ci --force
COPY source/ ./
RUN npm run build

FROM harbor.rcrumana.xyz/proxy-ghcr/open-webui/open-webui:v0.13.0@sha256:2272b0fb7c8783a016bcc179abb467cfa34590c99c5e6560fe0e9155b4820a09
COPY --from=frontend /src/build /app/build
COPY source/backend/open_webui/main.py /app/backend/open_webui/main.py
COPY source/backend/open_webui/routers/agent_platform.py /app/backend/open_webui/routers/agent_platform.py
