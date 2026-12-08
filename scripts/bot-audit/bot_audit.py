#!/usr/bin/env python3
"""Entry point of the bot-audit precheck (see README.md next to this file).

Kept tiny on purpose: anything that goes wrong while loading or running the
real code must still exit 0 for `check`, so the routine runs instead of being
skipped for ever.
"""
import os
import sys

try:
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import core

    code = core.main(sys.argv[1:])
except BaseException as exc:  # noqa: B036 - fail open, also on SystemExit
    snapshot = sys.argv[1:2] == ["snapshot"]
    try:
        print("bot-audit error: %s" % type(exc).__name__,
              file=sys.stderr if snapshot else sys.stdout)
    except BaseException:
        pass
    code = 2 if snapshot else 0
sys.exit(code)
