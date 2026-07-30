"""Central data-directory config so code runs on both Windows and the Pi.

On Windows nothing changes (default keeps C:\\Reports\\PurpleSalmon). On the Pi,
set the env var, e.g.:  export PURPLE_SALMON_REPORTS=/home/aditya/PurpleSalmon
"""
import os
from pathlib import Path

REPORTS = Path(os.environ.get("PURPLE_SALMON_REPORTS", r"C:\Reports\PurpleSalmon"))
REPORTS.mkdir(parents=True, exist_ok=True)
