"""Start the Dayline workbench from its project root."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main():
    joint = ROOT / 'dayline-joint'
    sys.path.insert(0, str(joint))
    from dayline_joint.ui import run

    return run(ROOT, joint / 'var/joint', home=True)


if __name__ == '__main__':
    raise SystemExit(main())
