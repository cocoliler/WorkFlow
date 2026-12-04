"""Copy a SQLite snapshot (including committed WAL data) to a new file."""
import argparse
from pathlib import Path

from .storage import SQLiteStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    SQLiteStore(options.source).backup_to(options.destination)
    print(options.destination)


if __name__ == "__main__":
    main()
