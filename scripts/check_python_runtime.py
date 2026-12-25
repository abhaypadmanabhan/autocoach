"""Fail CI if its selected Python differs from the production runtime."""
import argparse
from pathlib import Path
import platform


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-file", type=Path,
                        default=Path(__file__).resolve().parents[1] / "backend/runtime.txt")
    args = parser.parse_args()
    expected = args.runtime_file.read_text().strip().removeprefix("python-")
    actual = platform.python_version()
    if actual != expected:
        print(f"python-runtime: FAIL: workflow Python {actual} differs from runtime.txt {expected}")
        return 1
    print(f"python-runtime: PASS ({actual})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
