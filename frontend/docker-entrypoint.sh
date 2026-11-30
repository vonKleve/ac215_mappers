#!/bin/sh
# Substitute $PORT and $API_UPSTREAM into the nginx config, then start nginx.
set -e

# Where nginx proxies /api/. Default is the Compose service name.
export API_UPSTREAM="${API_UPSTREAM:-http://app:8000}"

envsubst '${PORT} ${API_UPSTREAM}' < /etc/nginx/conf.d/default.conf.template > /tmp/default.conf
cp /tmp/default.conf /etc/nginx/conf.d/default.conf

echo "nginx starting on port ${PORT}, proxying /api/ to ${API_UPSTREAM}"
exec nginx -g 'daemon off;'
