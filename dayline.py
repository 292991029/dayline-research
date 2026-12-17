"""Start the Dayline workbench from its project root."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main():
    joint = ROOT / 'dayline-joint'
    sys.path.insert(0, str(joint))
    from dayline_joint.dashboard import run

    wait_lock_ms = 3000 if '--wait-lock' in sys.argv[1:] else 0
    return run(ROOT, joint / 'var/joint', wait_lock_ms=wait_lock_ms)


if __name__ == '__main__':
    raise SystemExit(main())
