"""Ensure the local TCP relay (127.0.0.1:18080) is running.

The relay is a plain background process and does not survive VM restarts,
so the app starts it on demand.
"""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOST, PORT = "127.0.0.1", 18080


def relay_up() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=1.5):
            return True
    except OSError:
        return False


def ensure_relay() -> bool:
    if relay_up():
        return True
    python = os.path.join(HERE, ".venv", "bin", "python")
    if not os.path.exists(python):
        python = sys.executable
    log = open(os.path.join(HERE, "relay.log"), "ab")
    subprocess.Popen(
        [python, os.path.join(HERE, "tcprelay.py")],
        stdout=log, stderr=log, stdin=subprocess.DEVNULL,
        start_new_session=True, cwd=HERE)
    for _ in range(20):
        if relay_up():
            return True
        time.sleep(0.25)
    return relay_up()
