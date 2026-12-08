"""Resolve a deliberately selected local copy of editable picon sources."""
import os
from pathlib import Path


def add_source_argument(parser):
    parser.add_argument("--source-root", type=Path, default=None,
                        help="Directory holding the picons tree, e.g. main/ in the private source checkout")


def resolve_source_root(repo_root, supplied=None, *, default_minimum=1):
    """Use a local source tree only; never fetch or ask for private credentials."""
    override = supplied if supplied is not None else os.environ.get("WARDER_PICON_SOURCE_ROOT")
    root = Path(override).expanduser().resolve() if override is not None else Path(repo_root).resolve()
    picons = root / "picons"
    satellite_dirs = sum(p.is_dir() and p.name.lower().endswith(("e", "w"))
                         for p in picons.iterdir()) if picons.is_dir() else 0
    if satellite_dirs < default_minimum:
        raise ValueError(f"No complete satellite artwork tree under {picons}; "
                         "pass --source-root pointing to the private checkout's main directory")
    return root
