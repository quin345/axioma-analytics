"""Pre-registration integrity: the hypothesis tables of PREREGISTRATION.md and the lock.

    tables_md()   the section 10 tables, generated from registry.py
    digest()      SHA-256 over registry.py + PREREGISTRATION.md (bytes, in that order)
    write_lock()  prereg.lock (JSON: version, date, sha256, files); run once, at registration
    check()       (ok, detail): the files still hash to the lock
"""
import hashlib
import json
import pathlib

from . import registry as R

PKG = pathlib.Path(__file__).resolve().parent
FILES = ("registry.py", "PREREGISTRATION.md")
LOCK = PKG / "prereg.lock"
BEGIN, END = "<!-- tables:begin -->", "<!-- tables:end -->"


def tables_md():
    out = []
    for sym in R.SYMBOLS:
        out.append(f"### {sym}\n")
        out.append("| Key | Name | Family | Feature formula | Target | h | Sign | Controls | Tier | Min sample | Live bot |")
        out.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for h in R.hypotheses(sym):
            usable = R.TIERS[h.tier][1]
            mins = (f"{R.MIN_DAYS['discovery']}/{R.MIN_DAYS['validation']}/{R.MIN_DAYS['test']} valid days"
                    if usable else f"{R.MIN_LATE_DAYS} valid days (own split)")
            out.append(f"| {h.key} | {h.name} ({h.slug}) | {h.family} | {h.formula.replace('|', '/')} | {h.target} "
                       f"| 1, 5, 15 | {h.sign:+d} | {', '.join(h.controls) or '-'} | {h.tier} | {mins} | {h.live} |")
        out.append("")
    b = R.BASELINE
    out.append(f"Baseline (all symbols, scored, never picked): {b.key} {b.name}: {b.statement}")
    return "\n".join(out)


def render():
    """Rewrite the generated block of PREREGISTRATION.md (only before the lock)."""
    p = PKG / "PREREGISTRATION.md"
    text = p.read_text()
    block = f"{BEGIN}\n{tables_md()}\n{END}\n"
    if BEGIN in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1].lstrip("\n")
        text = head + block + tail
    else:
        text = text.rstrip("\n") + "\n\n" + block
    p.write_text(text)


def digest():
    h = hashlib.sha256()
    for f in FILES:
        h.update((PKG / f).read_bytes())
    return h.hexdigest()


def write_lock():
    LOCK.write_text(json.dumps(dict(version=R.PREREG_VERSION, date=R.PREREG_DATE, sha256=digest(),
                                    files=list(FILES)), indent=2) + "\n")
    return LOCK


def check():
    if not LOCK.exists():
        return False, "prereg.lock missing"
    lock = json.loads(LOCK.read_text())
    now = digest()
    if lock.get("sha256") != now:
        return False, f"pre-registration changed since the lock ({lock.get('sha256', '')[:12]} -> {now[:12]})"
    if lock.get("version") != R.PREREG_VERSION:
        return False, "version mismatch"
    return True, f"{R.PREREG_VERSION} sha256 {now[:12]}"
