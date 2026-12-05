#!/usr/bin/env python3
"""Opt-in test harness for restricted Linux executors; never live inference evidence."""
import os
import selectors
import sys

os.environ["RIGEL_TEST_INPROCESS_INFERENCE"] = "1"
os.environ["RIGEL_SKIP_BROWSER"] = "1"
original_select = selectors.EpollSelector.select


def polling_select(self, timeout=None):
    return original_select(self, min(timeout, 0.02) if timeout is not None else 0.02)


if __name__ == "__main__":
    print("Restricted tests: mocked inference transport, browser tests skipped, bounded selector polling. Not live inference verification.", flush=True)
    selectors.EpollSelector.select = polling_select
    import pytest
    raise SystemExit(pytest.main(sys.argv[1:] or ["-q"]))
