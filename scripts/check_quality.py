"""检查本次变更的 Python 文件；CI 可通过 --base 指定比较基线。"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def changed_python_files(base: str) -> list[str]:
    tracked = subprocess.check_output(
        ["git", "diff", "--name-only", "--diff-filter=AM", base, "--"], cwd=ROOT, text=True
    )
    untracked = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, text=True
    )
    return sorted(
        {
            name
            for name in (tracked + untracked).splitlines()
            if name.endswith(".py") and (ROOT / name).is_file()
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Python 变更格式与静态检查")
    parser.add_argument("--base", default="HEAD")
    args = parser.parse_args()
    files = changed_python_files(args.base)
    if not files:
        return
    for arguments in (["check"], ["format", "--check"]):
        subprocess.run([sys.executable, "-m", "ruff", *arguments, *files], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
