# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Ensure the project root is importable as ``src`` when running pytest."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
