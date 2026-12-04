# Build the React SPA, then serve it from NGINX (public gateway).
FROM node:22.14-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY index.html vite.config.ts tsconfig.json tsconfig.app.json tsconfig.node.json ./
COPY public ./public
COPY src ./src

RUN npm run build

FROM nginx:1.27-alpine

# Local Compose uses nginx.conf as-is. Production Compose renders
# nginx.prod.conf.template via docker-entrypoint.prod.sh + TRUSTED_PROXY_IP.
COPY nginx.conf /etc/nginx/nginx.conf
COPY nginx.prod.conf.template /etc/nginx/nginx.prod.conf.template
COPY docker-entrypoint.prod.sh /docker-entrypoint.prod.sh
# Normalize CRLF from Windows checkouts so the shebang runs in Alpine.
RUN sed -i 's/\r$//' /docker-entrypoint.prod.sh \
    && chmod +x /docker-entrypoint.prod.sh

COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=10s --timeout=5s --start-period=5s --retries=5 \
  CMD wget -q --spider http://127.0.0.1/health || exit 1

CMD ["nginx", "-g", "daemon off;"]
