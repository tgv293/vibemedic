"""Sample intentionally vulnerable Python module for VibeMedic Skill tests."""

import pickle
import subprocess

API_KEY = "sk-demo-hardcoded-not-a-real-key-12345"


def calculate(expr: str) -> object:
    return eval(expr)


def load_cache(blob: bytes) -> object:
    return pickle.loads(blob)


def ping_host(host: str) -> str:
    result = subprocess.run(f"ping -n 1 {host}", shell=True, capture_output=True, text=True, check=False)
    return result.stdout
