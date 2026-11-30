# The MAP frontend: a React app built with Vite, served by nginx on port 8080.

FROM node:22-alpine AS builder
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# The unprivileged nginx image runs as non-root on port 8080, and at start fills in the env vars
# in /etc/nginx/templates/*.template (here API_UPSTREAM) into /etc/nginx/conf.d/
FROM nginxinc/nginx-unprivileged:1.28-alpine
ENV API_UPSTREAM=http://app:8000
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=builder /app/dist /usr/share/nginx/html

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -qO- http://localhost:8080/health >/dev/null || exit 1
EXPOSE 8080
