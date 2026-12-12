from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class StorageBusy(RuntimeError):
    """SQLite could not acquire or commit a write transaction."""


class SQLiteStore:
    def __init__(self, db_path: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.busy_timeout_ms = busy_timeout_ms

    @contextmanager
    def connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path, timeout=self.busy_timeout_ms / 1000, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write(self):
        with self.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.execute("COMMIT")
            except sqlite3.OperationalError as error:
                if connection.in_transaction:
                    connection.rollback()
                if (getattr(error, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise StorageBusy("SQLite write transaction is busy") from error
                raise
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise

    def backup_to(self, destination: Path) -> None:
        source = self.db_path.resolve(strict=True)
        target = destination.resolve()
        if target == source:
            raise ValueError("Backup must use a different path")
        with target.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader:
                with closing(sqlite3.connect(target)) as writer:
                    reader.backup(writer)
                    if writer.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise ValueError("Backup integrity check failed")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
