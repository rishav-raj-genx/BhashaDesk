"""Generate or independently compare the five committed synthetic fixture files."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from bhashadesk.demo import generate_receipts

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    destination = ROOT / "fixtures/receipts"
    if args.check:
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = generate_receipts(directory)
            names = [*(receipt.filename for receipt in manifest.receipts), "manifest.json"]
            if any(
                not (destination / name).is_file()
                or (destination / name).read_bytes() != (directory / name).read_bytes()
                for name in names
            ):
                parser.exit(1, "Receipt fixtures differ; regenerate and review them.\n")
    else:
        generate_receipts(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
