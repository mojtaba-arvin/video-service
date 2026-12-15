#!/usr/bin/env python3
"""Wait for the local S3Mock HTTP listener before starting the application."""

import socket
import time

for _ in range(90):
    try:
        with socket.create_connection(("s3mock", 9090), timeout=2):
            break
    except OSError:
        time.sleep(2)
else:
    raise SystemExit("S3Mock did not open port 9090 within three minutes")
