import subprocess
import sys
from pathlib import Path

import pytest

FILES = sorted((Path(__file__).parent / "typefail").glob("*.py"))


@pytest.mark.parametrize("f", FILES, ids=lambda f: f.stem)
def test_privacy_misuse_does_not_type_check(f):
    r = subprocess.run([sys.executable, "-m", "pyright", "--pythonpath", sys.executable, str(f)], capture_output=True, text=True,
                       cwd=Path(__file__).parent.parent)
    assert r.returncode != 0 and "error" in r.stdout
