"""Allow `python -m slopberg` invocation."""

from slopberg.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
