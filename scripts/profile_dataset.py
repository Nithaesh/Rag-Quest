"""CLI entrypoint to run read-only dataset profiling and emit JSON/Markdown reports."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.structured.profile import profile_dataset, write_profile_outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Profile the MWI dataset read-only.")
    parser.add_argument(
        "--dataset-root",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw" / "mwi_dataset",
        help="Path to the dataset root directory.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "profile",
        help="Directory to write dataset_profile.json and dataset_profile_summary.md.",
    )
    args = parser.parse_args(argv)

    try:
        profile = profile_dataset(args.dataset_root)
        json_path, md_path = write_profile_outputs(profile, args.output_dir)
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    summary = profile["summary"]
    print(f"Profiled {summary['total_files']} files ({summary['total_bytes']} bytes).")
    print(f"Warnings: {summary['warning_count']}")
    print(f"JSON report: {json_path}")
    print(f"Markdown summary: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
