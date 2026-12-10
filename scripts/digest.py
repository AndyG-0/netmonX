#!/usr/bin/env python3
"""Run the weekly digest by hand (see collector/netmon_collector/digest.py for options):

    python3 scripts/digest.py            print the last 7 days
    python3 scripts/digest.py --send     send to NTFY_URL

The digest lives in the collector package so the collector image can run it for the compose `digest` profile.
Standard library only: this needs no installed packages.
"""

import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collector"))
runpy.run_module("netmon_collector.digest", run_name="__main__", alter_sys=True)
