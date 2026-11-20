"""Folders and the .env reader (the repo has no python-dotenv)."""
import os
import pathlib

PKG_DIR = pathlib.Path(__file__).resolve().parent
RESEARCH_DIR = PKG_DIR.parent
REPO_DIR = RESEARCH_DIR.parent
CACHE_DIR = pathlib.Path(os.environ.get("LEADLAG_CACHE", "").strip() or PKG_DIR / "cache")
OUTPUT_DIR = pathlib.Path(os.environ.get("LEADLAG_OUTPUT", "").strip()
                          or RESEARCH_DIR / "output" / "leadlag")
# LEADLAG_ENV_FILE overrides the .env location (a git worktree has no .env of its own; point it
# at the main checkout's file instead of copying secrets around).
ENV_FILE = pathlib.Path(os.environ.get("LEADLAG_ENV_FILE", "").strip() or REPO_DIR / ".env")


def read_env(path=None):
    """KEY=VALUE pairs from a dotenv file; values are never logged."""
    out = {}
    p = pathlib.Path(path if path is not None else ENV_FILE)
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
