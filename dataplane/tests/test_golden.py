"""Golden envelope samples: adapters must reproduce the committed files byte for byte, and every
sample must satisfy the envelope and payload JSON Schemas."""
import json
import os
from pathlib import Path

import pytest

from .. import schema_check
from ..envelope import Envelope, validate
from ..types import LEGACY, TYPES

CURRENT = sorted(set(TYPES) - LEGACY)
from . import golden_cases

GOLDEN = Path(__file__).parent / "golden"


def _path(name):
    return GOLDEN / f"{name}.v1.json"


@pytest.mark.parametrize("name", CURRENT)
def test_golden_sample(name):
    env = golden_cases.envelope(name)
    text = json.dumps(env.to_dict(), indent=2, sort_keys=False) + "\n"
    if os.environ.get("GOLDEN_UPDATE"):
        GOLDEN.mkdir(exist_ok=True)
        _path(name).write_text(text)
    assert _path(name).read_text() == text


@pytest.mark.parametrize("name", CURRENT)
def test_golden_valid_against_schemas(name):
    d = json.loads(_path(name).read_text())
    assert schema_check.check(d) == []
    env = Envelope.from_dict(d)
    validate(env, now=env.ts_recv)
    assert env.msg_id == f"{name}:{env.key}"


def test_every_type_has_a_schema_and_a_golden_sample():
    have = set(schema_check.available())
    for name in TYPES:
        assert (name, 1) in have
    for name in CURRENT:
        assert _path(name).exists()
