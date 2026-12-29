"""A test that fails and then hangs in its teardown is cut off by the time limit, with its stack."""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SMALL = """
import time
import pytest

@pytest.fixture
def slow_end():
    yield
    time.sleep(120)

def test_fails_then_hangs(slow_end):
    assert False, "the first failure"
"""


def test_a_teardown_that_hangs_after_a_failure_is_cut_off_and_shows_where(tmp_path):
    (tmp_path / "conftest.py").write_text(
        "from tests.support.time_limit import pytest_exception_interact, pytest_timeout_set_timer\n", encoding="utf-8")
    (tmp_path / "test_small.py").write_text(SMALL, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--timeout=2", "--timeout-method=thread", "test_small.py"],
        cwd=tmp_path, env={**env, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=25)
    said = done.stdout + done.stderr
    assert done.returncode != 0 and time.monotonic() - started < 25
    assert "Timeout" in said and "in slow_end" in said, said
