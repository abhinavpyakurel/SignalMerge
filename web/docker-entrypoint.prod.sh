#!/bin/sh
# Production gateway entrypoint: render nginx.conf from TRUSTED_PROXY_IP, then start.
set -e

if [ -z "${TRUSTED_PROXY_IP}" ]; then
  echo "TRUSTED_PROXY_IP is required for the production gateway" >&2
  exit 1
fi

export TRUSTED_PROXY_IP
envsubst '${TRUSTED_PROXY_IP}' \
  < /etc/nginx/nginx.prod.conf.template \
  > /etc/nginx/nginx.conf

exec nginx -g "daemon off;"
