#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
ENV_EXAMPLE="$ROOT_DIR/video-streaming/video_streaming/.env.example"
ENV_FILE="$ROOT_DIR/video-streaming/video_streaming/.env"
CERT_DIR="$ROOT_DIR/scripts/local-dev/certs"

if ! command -v openssl >/dev/null 2>&1; then
    echo "OpenSSL is required to create the local Keycloak HTTPS and gRPC TLS certificates." >&2
    exit 1
fi

if [ ! -f "$ENV_FILE" ]; then
    cp "$ENV_EXAMPLE" "$ENV_FILE"
    echo "Created local environment file: video-streaming/video_streaming/.env"
else
    echo "Keeping existing local environment file."
fi

mkdir -p "$CERT_DIR" "$ROOT_DIR/tmp/downloaded_videos" "$ROOT_DIR/tmp/transcoded_videos"

if [ ! -s "$CERT_DIR/ca.crt" ] || [ ! -s "$CERT_DIR/ca.key" ] || \
   [ ! -s "$CERT_DIR/keycloak.crt" ] || [ ! -s "$CERT_DIR/keycloak.key" ] || \
   [ ! -s "$CERT_DIR/grpc-server.crt" ] || [ ! -s "$CERT_DIR/grpc-server.key" ]; then
    rm -f "$CERT_DIR/ca.crt" "$CERT_DIR/ca.key" \
        "$CERT_DIR/keycloak.crt" "$CERT_DIR/keycloak.key" \
        "$CERT_DIR/grpc-server.crt" "$CERT_DIR/grpc-server.key" \
        "$CERT_DIR/keycloak.csr" "$CERT_DIR/grpc-server.csr" \
        "$CERT_DIR/ca.srl" "$CERT_DIR/keycloak.ext" "$CERT_DIR/grpc-server.ext"

    openssl req -x509 -newkey rsa:3072 -sha256 -days 3650 -nodes \
        -keyout "$CERT_DIR/ca.key" \
        -out "$CERT_DIR/ca.crt" \
        -subj "/CN=video-service-local-development-ca"

    openssl req -new -newkey rsa:2048 -nodes \
        -keyout "$CERT_DIR/keycloak.key" \
        -out "$CERT_DIR/keycloak.csr" \
        -subj "/CN=keycloak"

    cat > "$CERT_DIR/keycloak.ext" <<'EOF'
subjectAltName=DNS:keycloak,DNS:localhost,IP:127.0.0.1
extendedKeyUsage=serverAuth
keyUsage=digitalSignature,keyEncipherment
EOF

    openssl x509 -req -in "$CERT_DIR/keycloak.csr" \
        -CA "$CERT_DIR/ca.crt" -CAkey "$CERT_DIR/ca.key" -CAcreateserial \
        -out "$CERT_DIR/keycloak.crt" -days 825 -sha256 \
        -extfile "$CERT_DIR/keycloak.ext"

    openssl req -new -newkey rsa:2048 -nodes \
        -keyout "$CERT_DIR/grpc-server.key" \
        -out "$CERT_DIR/grpc-server.csr" \
        -subj "/CN=video-streaming"

    cat > "$CERT_DIR/grpc-server.ext" <<'EOF'
subjectAltName=DNS:video-streaming,DNS:localhost,IP:127.0.0.1
extendedKeyUsage=serverAuth
keyUsage=digitalSignature,keyEncipherment
EOF

    openssl x509 -req -in "$CERT_DIR/grpc-server.csr" \
        -CA "$CERT_DIR/ca.crt" -CAkey "$CERT_DIR/ca.key" -CAcreateserial \
        -out "$CERT_DIR/grpc-server.crt" -days 825 -sha256 \
        -extfile "$CERT_DIR/grpc-server.ext"

    rm -f "$CERT_DIR/keycloak.csr" "$CERT_DIR/grpc-server.csr" \
        "$CERT_DIR/ca.srl" "$CERT_DIR/keycloak.ext" "$CERT_DIR/grpc-server.ext"
    chmod 600 "$CERT_DIR/ca.key" "$CERT_DIR/keycloak.key" "$CERT_DIR/grpc-server.key"
    chmod 644 "$CERT_DIR/ca.crt" "$CERT_DIR/keycloak.crt" "$CERT_DIR/grpc-server.crt"
    echo "Created local-only Keycloak HTTPS and gRPC TLS certificates."
else
    echo "Keeping existing local HTTPS and gRPC TLS certificates."
fi

chgrp "$(id -g)" "$CERT_DIR/keycloak.key"
chmod 640 "$CERT_DIR/keycloak.key"

echo "Keycloak certificate key is readable only by its owner and local Compose group."
echo "Preparation complete. Start the stack with: LOCAL_GID=$(id -g) docker compose up --build -d"
