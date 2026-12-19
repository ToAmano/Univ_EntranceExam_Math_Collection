"""Shrink large generated SVGs in a built site before deployment."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SVGO = ROOT / "web/node_modules/.bin/svgo"


def optimize(svg: Path, svgo: Path) -> int:
    original_size = svg.stat().st_size
    with tempfile.NamedTemporaryFile(dir=svg.parent, suffix=".svg", delete=False) as output:
        temporary = Path(output.name)
    try:
        result = subprocess.run(
            [str(svgo), "--input", str(svg), "--output", str(temporary)],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise RuntimeError(f"SVGO failed for {svg}: {result.stderr or result.stdout}")
        optimized_size = temporary.stat().st_size
        if optimized_size < original_size:
            os.replace(temporary, svg)
            return original_size - optimized_size
        return 0
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--min-bytes", type=int, default=1_000_000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--svgo", type=Path, default=DEFAULT_SVGO)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error(f"not a directory: {args.directory}")
    if not args.svgo.is_file():
        parser.error(f"SVGO is missing: {args.svgo}")
    if args.workers < 1 or args.min_bytes < 0:
        parser.error("--workers must be positive and --min-bytes must be nonnegative")

    files = sorted(
        path for path in args.directory.rglob("*.svg")
        if path.stat().st_size >= args.min_bytes
    )
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        savings = list(executor.map(lambda path: optimize(path, args.svgo), files))
    print(f"Optimized {sum(saved > 0 for saved in savings)}/{len(files)} SVGs; "
          f"saved {sum(savings):,} bytes ({sum(savings) / 1_000_000:.1f} MB)")


if __name__ == "__main__":
    main()
