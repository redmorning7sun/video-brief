"""Repository self-check: syntax compilation, PowerShell parsing, and offline unit tests."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def main():
    py_files = sorted([*SCRIPTS.glob("*.py"), *(ROOT / "tests").glob("*.py")])
    for path in py_files:
        subprocess.run([sys.executable, "-m", "py_compile", str(path)], check=True)
        print(f"py_compile OK: {path.relative_to(ROOT)}")

    ps_files = sorted(SCRIPTS.glob("*.ps1"))
    if ps_files:
        ps_check = (
            "& { "
            "$errors = $null; "
            "foreach ($f in $args) { "
            "[void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$null, [ref]$errors); "
            "if ($errors) { $errors | ForEach-Object { Write-Error $_ }; exit 1 } "
            "Write-Output ('ps_parse OK: ' + (Split-Path $f -Leaf)) "
            "} }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-InputFormat", "None", "-Command", ps_check, *map(str, ps_files)],
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )

    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
