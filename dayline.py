"""Launch the Dayline workbench from any working directory."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

if __name__ == '__main__':
    raise SystemExit(subprocess.call([sys.executable, '-B', str(ROOT / 'dayline-joint/joint_research.py'),
                                     '--project', str(ROOT), 'gui', '--home'], cwd=ROOT))
