#!/bin/sh
set -eu

address=${KVAZAR_WEB_BIND_ADDRESS:?LAN IPv4 bind address required}
http=${KVAZAR_WEB_HTTP_PORT:-}
https=${KVAZAR_WEB_HTTPS_PORT:-}
case "$address" in *[!0-9.]*) exit 1 ;; esac
for port in "$http" "$https"; do
    case "$port" in
        '') continue ;;
        0*|*[!0-9]*|??????*) echo 'Invalid panel listener port' >&2; exit 1 ;;
    esac
    [ "$port" -le 65535 ] || exit 1
done
if [ "$http" = "$https" ]; then
    echo 'Configure distinct panel listener ports or disable one listener' >&2
    exit 1
fi

KVAZAR_WEB_LISTEN_HTTP=
KVAZAR_WEB_LISTEN_HTTPS=
KVAZAR_WEB_TLS_DIRECTIVES=
KVAZAR_WEB_HTTP_AUTHORITY=
if [ -n "$http" ]; then
    KVAZAR_WEB_LISTEN_HTTP="listen $address:$http default_server;"
    KVAZAR_WEB_HTTP_AUTHORITY=$address
    if [ "$http" != 80 ]; then KVAZAR_WEB_HTTP_AUTHORITY=$address:$http; fi
fi
if [ -n "$https" ]; then
    KVAZAR_WEB_LISTEN_HTTPS="listen $address:$https ssl default_server;"
    KVAZAR_WEB_TLS_DIRECTIVES='ssl_certificate /etc/kvazar-web/tls/cert.pem;
    ssl_certificate_key /etc/kvazar-web/tls/key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;'
fi
export KVAZAR_WEB_LISTEN_HTTP KVAZAR_WEB_LISTEN_HTTPS KVAZAR_WEB_TLS_DIRECTIVES KVAZAR_WEB_HTTP_AUTHORITY
exec "$@"
