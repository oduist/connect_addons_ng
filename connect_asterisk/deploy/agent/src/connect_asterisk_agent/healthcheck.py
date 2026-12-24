"""Probe the local listener directly, including private-address binds."""
from http.client import HTTPConnection
import os
import sys


def healthy(path):
    host = os.getenv("HTTP_BIND_HOST", "127.0.0.1")
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    conn = HTTPConnection(host, int(os.getenv("HTTP_BIND_PORT", "8082")), timeout=4)
    try:
        conn.request("GET", path)
        with conn.getresponse() as response:
            return response.status == 200
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(0 if healthy(sys.argv[1]) else 1)
