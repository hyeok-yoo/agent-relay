"""Launcher used by hooks and MCP configs: makes the package importable without installation."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":
    if sys.argv[1:3] == ["guard", "--agent"] and len(sys.argv) == 4:  # hot path: hooks run this often
        from polycrew.policy import run_guard
        sys.exit(run_guard(sys.argv[3]))
    from polycrew.__main__ import main
    sys.exit(main())
