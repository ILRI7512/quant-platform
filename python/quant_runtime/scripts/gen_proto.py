"""Regenerates the Python protobuf/gRPC stubs from ``proto/``.

Run from the repository root::

    python python/quant_runtime/scripts/gen_proto.py

The generated files are committed so that the runtime and its tests work
without ``protoc`` on PATH. They are, however, generated code: never edit them
by hand, and re-run this script whenever a ``.proto`` file changes.

The Rust side uses the same ``proto/`` tree through ``crates/proto-gen``, so
there is exactly one definition of every message.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# python/quant_runtime/scripts/gen_proto.py -> repository root
REPO_ROOT = Path(__file__).resolve().parents[3]
PROTO_ROOT = REPO_ROOT / "proto"
OUT_DIR = REPO_ROOT / "python" / "quant_runtime" / "src" / "quant_runtime" / "_generated"

# Files protoc needs to import but does not generate code for. Discovered from
# the tree rather than listed by hand: a manual list silently omits the next
# protocol file, and the omission only shows up as an ImportError at runtime.
PROTO_FILES = sorted(
    str(path.relative_to(PROTO_ROOT)).replace("\\", "/")
    for path in PROTO_ROOT.rglob("*.proto")
)


def main(argv: list[str]) -> int:
    """Returns a process exit code."""
    if not PROTO_ROOT.is_dir():
        print(f"proto directory not found: {PROTO_ROOT}", file=sys.stderr)
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _write_package_marker()

    command = [
        sys.executable,
        "-m",
        "grpc_tools.protoc",
        f"--proto_path={PROTO_ROOT}",
        f"--python_out={OUT_DIR}",
        f"--grpc_python_out={OUT_DIR}",
        f"--pyi_out={OUT_DIR}",
        *PROTO_FILES,
    ]
    print(" ".join(command))
    completed = subprocess.run(command, cwd=REPO_ROOT, check=False)
    if completed.returncode != 0:
        return completed.returncode

    _rewrite_imports()
    _write_nested_package_markers()
    print(f"generated {len(PROTO_FILES)} proto file(s) into {OUT_DIR}")
    return 0


def _write_package_marker() -> None:
    """Makes ``_generated`` a regular package.

    Without ``__init__.py`` the directory would be a namespace package, and the
    absolute imports protoc emits for sibling protos would resolve against the
    top-level namespace instead of this one.
    """
    marker = OUT_DIR / "__init__.py"
    if not marker.exists():
        marker.write_text(
            '"""Generated protobuf and gRPC stubs. Do not edit; see scripts/gen_proto.py."""\n',
            encoding="utf-8",
        )


def _write_nested_package_markers() -> None:
    """Adds ``__init__.py`` to every generated proto package.

    protoc emits relative imports between sibling protos, which only works if
    each generated directory is a real package rather than a namespace.
    """
    for directory in sorted(OUT_DIR.rglob("*")):
        if directory.is_dir() and not (directory / "__init__.py").exists():
            (directory / "__init__.py").write_text("", encoding="utf-8")


def _rewrite_imports() -> None:
    """Rewrites protoc's absolute imports into package-relative ones.

    protoc emits ``import quant.v1.common_pb2 as ...``, which only resolves if
    ``quant/`` is on ``sys.path``. Rewriting to a relative import keeps the
    generated code importable from the installed package.
    """
    for path in OUT_DIR.rglob("*_pb2*.py"):
        text = path.read_text(encoding="utf-8")
        rewritten = text.replace("from quant.v1 import ", "from . import ").replace(
            "import quant.v1.", "from . import quant.v1."
        )
        if rewritten != text:
            path.write_text(rewritten, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
