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
# njs (nginx's JavaScript module, in this image) runs nginx/token.js, which adds app's identity
# token in the cloud. nginx's workers drop the environment except the variables named by `env`.
USER root
RUN printf 'load_module modules/ngx_http_js_module.so;\nenv ID_TOKEN_AUDIENCE;\nenv GCE_METADATA_HOST;\n' \
        | cat - /etc/nginx/nginx.conf > /tmp/nginx.conf \
    && mv /tmp/nginx.conf /etc/nginx/nginx.conf
USER 101
# app's address. ID_TOKEN_AUDIENCE (app's URL) is set only in the cloud; without it no token is sent
ENV API_UPSTREAM=http://app:8000
# Which X-Forwarded-For entry, from the end, is the client's IP (nginx/default.conf.template):
# 1 on Cloud Run; the GKE Deployment sets 2
ENV CLIENT_IP_ENTRY=1
# The image then puts the container's DNS servers in NGINX_LOCAL_RESOLVERS, for `resolver`
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY nginx/default.conf.template nginx/app-proxy.inc.template /etc/nginx/templates/
COPY nginx/token.js /etc/nginx/njs/token.js
COPY --from=builder /app/dist /usr/share/nginx/html

# 127.0.0.1, not localhost: in Alpine localhost resolves to ::1 first, and nginx listens on IPv4 only
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8080/health >/dev/null || exit 1
EXPOSE 8080
