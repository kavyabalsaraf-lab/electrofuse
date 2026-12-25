"""PythonAnywhere WSGI configuration for Electrofuse.

Copy the contents of this file into the WSGI file on PythonAnywhere's Web tab
after replacing YOUR_PA_USERNAME with your actual PythonAnywhere username.
"""

import os
import sys
from pathlib import Path

PROJECT_DIR = Path("/home/YOUR_PA_USERNAME/electrofuse")
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

os.environ.setdefault("FLASK_ENV", "production")
os.environ.setdefault("FLASK_DEBUG", "0")

from run import app as application  # noqa: E402, F401
