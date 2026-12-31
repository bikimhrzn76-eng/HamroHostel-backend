"""Reads the local backend/.env file. Used by settings and by the check_delivery command."""
import os
from pathlib import Path


def read_dotenv(path):
    """Returns the KEY=value pairs in a .env file, or {} if the file does not exist."""
    path = Path(path)
    if not path.exists():
        return {}
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_dotenv(path):
    """Copies the file's values into os.environ. A variable already set in the terminal or on Render is never replaced."""
    for key, value in read_dotenv(path).items():
        os.environ.setdefault(key, value)
