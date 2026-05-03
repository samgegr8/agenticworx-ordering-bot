"""pytest configuration — adds lambdas/ to sys.path so tests import shared as a package."""
import sys
from pathlib import Path

# Add lambdas/ so `from shared.x import y` works in tests
sys.path.insert(0, str(Path(__file__).parent / "lambdas"))
