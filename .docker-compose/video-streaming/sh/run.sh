#!/bin/sh

# WAIT_FOR is a comma-separated list of <hostname>:<port> endpoints.
set -eu

WAIT_FOR="${WAIT_FOR:-}"
printf "\033[0;32m > Wait for server endpoints: %s ...\n" "$WAIT_FOR"

if [ -n "$WAIT_FOR" ]; then
    old_ifs=$IFS
    IFS=,
    for endpoint in $WAIT_FOR; do
        host=${endpoint%:*}
        port=${endpoint##*:}
        if [ "$host" = "$endpoint" ] || [ -z "$host" ] || [ "$port" = "$endpoint" ]; then
            printf "\033[0;31m > Invalid WAIT_FOR endpoint: %s\n" "$endpoint" >&2
            exit 1
        fi
        count=120
        until python -c 'import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2).close()' "$host" "$port" 2>/dev/null; do
            count=$((count - 1))
            if [ "$count" -le 0 ]; then
                printf "\033[0;31m > Timed out waiting for %s:%s\n" "$host" "$port" >&2
                exit 1
            fi
            sleep 2
        done
        printf "\033[0;32m > %s:%s is ready.\n" "$host" "$port"
    done
    IFS=$old_ifs
fi

# Generate the gRPC modules from the checked-in proto before either
# Circus watcher imports the application. The application source is mounted
# into the image at this path by docker-compose.yml.
APP_DIR="${APP_DIR:-/opt/workdir/video-streaming}"
printf "\033[0;32m > Generate gRPC Python modules ...\n"
if ! (cd "${APP_DIR}/scripts" && sh generate_grpc_codes.sh); then
    printf "\033[0;31m > gRPC code generation failed!!\n" >&2
    exit 1
fi

printf "\033[0;32m > Start Server ...\n"
printf "\033[0m\n"

circusd /etc/circus.ini
