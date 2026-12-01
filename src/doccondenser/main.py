"""Process entry point (tech spec §8.13)."""

import sys

from doccondenser.app import run_application


def main() -> None:
    sys.exit(run_application(sys.argv))


if __name__ == "__main__":
    main()
