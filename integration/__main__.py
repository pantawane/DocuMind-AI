"""Run in a clean process. Never forward application, libpq or Compose settings."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(
        "start", "inspect", "psql", "rehearse", "test", "security", "clean", "offline",
    ))
    args = parser.parse_args()
    keys = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP",
            "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "PROGRAMFILES",
            "HOME", "HOMEDRIVE", "HOMEPATH")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(COMPOSE_DISABLE_ENV_FILE="1", PYTHONUTF8="1", HF_HUB_OFFLINE="1")
    return subprocess.call([sys.executable, "-m", "integration.runner", args.action],
                           cwd=ROOT, env=env)


if __name__ == "__main__":
    sys.exit(main())
