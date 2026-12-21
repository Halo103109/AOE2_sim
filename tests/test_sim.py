"""Include standalone simulator tests in the repository-wide discovery command."""
from pathlib import Path


def load_tests(loader, tests, pattern):
    root = Path(__file__).resolve().parents[1]
    # A separate loader avoids changing the parent discovery's top-level directory.
    return type(loader)().discover(str(root / "sim" / "tests"), "test*.py", top_level_dir=str(root))
