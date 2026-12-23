#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROTOS_DIR="${SCRIPT_DIR}/../video_streaming/grpc/protos"
COPY_TO="${SCRIPT_DIR}/../examples"

mkdir -p "${COPY_TO}"

# Generate every versioned gRPC contract from its source proto.
for proto_file in "${PROTOS_DIR}"/*.proto; do
    [ -f "${proto_file}" ] || continue
    python -m grpc_tools.protoc \
        -I "${PROTOS_DIR}" \
        --python_out="${PROTOS_DIR}" \
        --grpc_python_out="${PROTOS_DIR}" \
        "${proto_file}"
done

# Keep standalone example clients importable (they are not a Python package).
for generated_file in "${PROTOS_DIR}"/*_pb2.py "${PROTOS_DIR}"/*_pb2_grpc.py; do
    [ -f "${generated_file}" ] || continue
    cp "${generated_file}" "${COPY_TO}/"
done

# Package-local gRPC modules must use relative imports. Python performs the
# rewrite so the script behaves the same on GNU/Linux and macOS.
python - "${PROTOS_DIR}" <<'PY'
from pathlib import Path
import re
import sys

proto_dir = Path(sys.argv[1])
for grpc_module in proto_dir.glob("*_pb2_grpc.py"):
    module_name = grpc_module.name.removesuffix("_grpc.py")
    source = grpc_module.read_text(encoding="utf-8")
    source = re.sub(
        rf"^import {re.escape(module_name)} as ",
        f"from . import {module_name} as ",
        source,
        flags=re.MULTILINE,
    )
    grpc_module.write_text(source, encoding="utf-8")
PY
