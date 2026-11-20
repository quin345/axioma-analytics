"""Folders and the .env reader (the repo has no python-dotenv)."""
import os
import pathlib

PKG_DIR = pathlib.Path(__file__).resolve().parent
RESEARCH_DIR = PKG_DIR.parent
REPO_DIR = RESEARCH_DIR.parent
CACHE_DIR = pathlib.Path(os.environ.get("LEADLAG_CACHE", "").strip() or PKG_DIR / "cache")
OUTPUT_DIR = pathlib.Path(os.environ.get("LEADLAG_OUTPUT", "").strip()
                          or RESEARCH_DIR / "output" / "leadlag")
ENV_FILE = REPO_DIR / ".env"


def read_env(path=ENV_FILE):
    """KEY=VALUE pairs from a dotenv file; values are never logged."""
    out = {}
    p = pathlib.Path(path)
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[len("export "):].strip()
        out[k] = v.strip().strip("\"'")
    return out
