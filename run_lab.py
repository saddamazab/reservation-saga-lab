"""Start three loopback processes. The demo flag uses temporary state."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from common import request


class Cluster:
    def __init__(self, directory, base_port=0):
        self.directory = Path(directory).resolve()
        self.base_port = base_port
        self.processes = {}
        self.address = {}

    def start(self, role):
        offset = {"booking": 0, "slots": 1, "credits": 2}[role]
        port = self.base_port + offset if self.base_port else 0
        env = {**os.environ, "HOST": "127.0.0.1", "PORT": str(port),
               "DATA_DIR": str(self.directory / role)}
        if role == "booking":
            env.update(SLOTS_ADDRESS=self.address["slots"], CREDITS_ADDRESS=self.address["credits"])
        child = subprocess.Popen([sys.executable, str(Path(__file__).with_name(role + ".py"))],
                                 env=env, stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.processes[role] = child
        line = child.stdout.readline()
        if " listening at " not in line:
            raise RuntimeError(f"{role} failed to start. Check its port and data directory.")
        self.address[role] = line.strip().split()[-1]
        if request(self.address[role], "/health") != (200, {"service": role}):
            raise RuntimeError(f"{role} health check failed")

    def stop(self, role):
        child = self.processes.pop(role)
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stdout.close()

    def submit(self, key, slot="dawn", wallet="blue", fault="none"):
        return request(self.address["booking"], "/bookings",
                       {"slot": slot, "wallet": wallet, "fault": fault},
                       {"Idempotency-Key": key})

    def resume(self, key):
        return request(self.address["booking"], f"/bookings/{key}/resume", {})


@contextmanager
def running(directory, base_port=0):
    lab = Cluster(directory, base_port)
    try:
        for role in ("slots", "credits", "booking"):
            lab.start(role)
        yield lab
    finally:
        for role in reversed(list(lab.processes)):
            lab.stop(role)


def demo():
    with tempfile.TemporaryDirectory() as directory, running(directory) as lab:
        for key, wallet, fault in (("A", "empty", "release"), ("B", "blue", "authorize")):
            status, view = lab.submit(key, wallet=wallet, fault=fault)
            print(key, status, view["state"], view["events"][-1])
            print("  Active slots", request(lab.address["slots"], "/slots")[1])
            print("  Wallets", request(lab.address["credits"], "/wallets")[1])
        lab.stop("booking")
        lab.start("booking")
        print("After coordinator restart", request(lab.address["booking"], "/pending")[1])
        for key in ("A", "B"):
            _, view = lab.resume(key)
            print(key, " -> ".join(view["events"]))
        print("Final ownership", request(lab.address["slots"], "/slots")[1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Run a short failure experiment and exit")
    parser.add_argument("--state", default="state", help="Persistent directory for interactive mode")
    args = parser.parse_args()
    if args.demo:
        demo()
    else:
        try:
            with running(args.state, base_port=7180) as cluster:
                for name, address in cluster.address.items():
                    print(f"{name:8s} http://{address}", flush=True)
                while all(child.poll() is None for child in cluster.processes.values()):
                    time.sleep(1)
                raise SystemExit("A service stopped unexpectedly.")
        except KeyboardInterrupt:
            pass
