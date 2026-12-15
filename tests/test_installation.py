import subprocess
import sys


def test_installed_package_imports_quietly_outside_checkout(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", "-c", "import server"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr == ""
