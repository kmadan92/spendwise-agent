import os
from pathlib import Path
import subprocess
import sys
import unittest


BACKEND = Path(__file__).resolve().parents[1]


class MigrationConfigTests(unittest.TestCase):
    def run_offline(self, database_url: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                str(BACKEND / "alembic.ini"),
                "upgrade",
                "head",
                "--sql",
            ],
            cwd=BACKEND.parent,
            env={**os.environ, "DATABASE_URL": database_url},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_url_fails_explicitly(self) -> None:
        result = self.run_offline("")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Set DATABASE_URL", result.stderr)

    def test_unsupported_driver_fails_explicitly(self) -> None:
        result = self.run_offline("sqlite://")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL must use postgresql://", result.stderr)

    def test_environment_url_supports_offline_postgres_and_encoded_password(self) -> None:
        for scheme in ("postgresql", "postgresql+psycopg"):
            with self.subTest(scheme=scheme):
                result = self.run_offline(
                    f"{scheme}://test:p%40ss%25word@127.0.0.1:1/test?sslmode=require"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("PostgresqlImpl", result.stderr)


if __name__ == "__main__":
    unittest.main()
