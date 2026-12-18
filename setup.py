from pathlib import Path

from setuptools import find_packages, setup

ROOT = Path(__file__).resolve().parent
REQ_FILE = ROOT / "requirements.txt"

if REQ_FILE.exists():
    install_requires = [
        line.strip()
        for line in REQ_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
else:
    install_requires = []

setup(
    name="datasentinel",
    version="2.1.0",
    description="Multi-agent data quality analysis and profiling platform for DuckDB, PostgreSQL, and Snowflake",
    python_requires=">=3.10",
    packages=find_packages(exclude=["tests", "tests.*"]),
    install_requires=install_requires,
)
