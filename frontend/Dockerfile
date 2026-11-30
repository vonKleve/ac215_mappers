# MAP Frontend — React SPA served by nginx
#
# Stage 1: build static assets
# Stage 2: serve with nginx on $PORT (Cloud Run injects this; default 8080)

# ---- Build stage ----
FROM node:22-alpine AS builder

WORKDIR /app

# Install dependencies from lockfile; generate it with `npm install` first time
COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# ---- Runtime stage ----
FROM nginx:1.28-alpine AS runtime

# Cloud Run sets PORT; default for local dev
ENV PORT=8080

# Remove defaults
RUN rm -rf /etc/nginx/conf.d/default.conf /usr/share/nginx/html/*

# Copy template and assets
COPY nginx/default.conf.template /etc/nginx/conf.d/default.conf.template
COPY --from=builder /app/dist /usr/share/nginx/html

# Start script: substitute $PORT, then start nginx
COPY docker-entrypoint.sh /
RUN chmod +x /docker-entrypoint.sh

# Security: non-root
RUN touch /var/run/nginx.pid \
    && chown -R nginx:nginx /var/run/nginx.pid /var/cache/nginx /etc/nginx /usr/share/nginx/html
USER nginx

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -qO- http://localhost:${PORT}/health >/dev/null || exit 1

EXPOSE 8080
ENTRYPOINT ["/docker-entrypoint.sh"]
