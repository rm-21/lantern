"""The ``lantern`` command: argument parsing, output and exit codes (DESIGN.md §5)."""

import sys


def main(argv: list[str]) -> int:
    """Run the command line; nothing is built yet.

    Args:
        argv: The arguments after the program name.

    Returns:
        The process exit code.
    """
    del argv
    print("lantern: nothing built yet", file=sys.stderr)
    return 1


def main_exit() -> None:
    """Entry point for the ``lantern`` script."""
    sys.exit(main(sys.argv[1:]))
