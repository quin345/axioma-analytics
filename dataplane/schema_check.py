"""JSON Schema validation for envelopes and payloads (files under dataplane/schemas/)."""
import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).parent / "schemas"


@lru_cache(maxsize=None)
def _validator(name, sv):
    path = SCHEMA_DIR / name / f"v{sv}.json"
    if not path.exists():
        raise KeyError(f"no schema {name} v{sv}")
    return Draft202012Validator(json.loads(path.read_text()))


def available():
    """[(name, sv)] for every schema file."""
    return sorted((p.parent.name, int(p.stem[1:])) for p in SCHEMA_DIR.glob("*/v*.json"))


def errors_envelope(d):
    return [e.message for e in _validator("envelope", 1).iter_errors(d)]


def errors_payload(type_, sv, payload):
    return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in _validator(type_, sv).iter_errors(payload)]


def check(env_dict):
    """All schema errors for a decoded envelope dict (empty list = valid)."""
    errs = errors_envelope(env_dict)
    if not errs:
        errs = errors_payload(env_dict["type"], env_dict["sv"], env_dict["payload"])
    return errs
