"""Where caches and outputs live.

* SHARED: the main checkout (deployment root). Its research caches are gitignored and exist only there; they are
  READ here, never written: binance_wide/cache/parsed, binance1m/cache/parsed, leadlag/cache/binance.
  Default: the part of this file's path before /.claude/worktrees/ (else this repo); override SF_SHARED_ROOT.
* LOCAL cache (written): research/strategy_factory/cache of THIS checkout (gitignored): new archive downloads
  (raw zips in their own folders, parsed parquet) and the Fabric chunk cache. Override SF_CACHE.
* OUTPUT (written): research/output/strategy_factory/RUN_ID of this checkout (gitignored). Override SF_OUTPUT.
* CATALOG (committed): research/strategy_catalog of this checkout. Override SF_CATALOG (tests).
"""
import os
import pathlib

PKG = pathlib.Path(__file__).resolve().parent
RESEARCH = PKG.parent
REPO = RESEARCH.parent


def shared_root():
    env = os.environ.get("SF_SHARED_ROOT", "").strip()
    if env:
        return pathlib.Path(env)
    s = str(REPO)
    marker = os.sep + ".claude" + os.sep + "worktrees" + os.sep
    return pathlib.Path(s.split(marker)[0]) if marker in s else REPO


def shared_parsed_dirs():
    """Read-only parsed-archive folders of the main checkout, most specific first."""
    r = shared_root() / "research"
    return dict(bw=r / "binance_wide" / "cache" / "parsed", b1=r / "binance1m" / "cache" / "parsed",
                ll=r / "leadlag" / "cache" / "binance")


def cache_dir():
    return pathlib.Path(os.environ.get("SF_CACHE", "").strip() or PKG / "cache")


def output_dir():
    return pathlib.Path(os.environ.get("SF_OUTPUT", "").strip() or RESEARCH / "output" / "strategy_factory")


def catalog_dir():
    return pathlib.Path(os.environ.get("SF_CATALOG", "").strip() or RESEARCH / "strategy_catalog")
