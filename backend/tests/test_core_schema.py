import asyncio
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, inspect, pool, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError

from backend.app.dependencies import get_current_user
from backend.app.main import create_app


BACKEND = Path(__file__).resolve().parents[1]


@unittest.skipUnless(
    os.environ.get("RUN_DATABASE_TESTS") == "1",
    "Set RUN_DATABASE_TESTS=1 to test in a disposable local PostgreSQL database.",
)
class CoreSchemaTests(unittest.TestCase):
    engine: Engine
    test_url: URL

    @classmethod
    def setUpClass(cls) -> None:
        load_dotenv(BACKEND / ".env", override=False)
        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            raise RuntimeError("Set DATABASE_URL in the environment or backend\\.env.")
        url = make_url(database_url)
        if url.drivername not in ("postgresql", "postgresql+psycopg"):
            raise ValueError("Database tests require a PostgreSQL URL.")
        if url.host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Database tests require a localhost PostgreSQL server.")
        url = url.set(drivername="postgresql+psycopg")
        admin = create_engine(
            url,
            isolation_level="AUTOCOMMIT",
            poolclass=pool.NullPool,
            connect_args={"connect_timeout": 10},
        )
        cls.addClassCleanup(admin.dispose)
        database_name = f"spendwise_test_{uuid4().hex}"
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{database_name}"')
        print(f"\nCreated disposable database: {database_name}", flush=True)

        def drop_test_database() -> None:
            with admin.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE "{database_name}"')
            print(f"Dropped disposable database: {database_name}", flush=True)

        cls.addClassCleanup(drop_test_database)
        cls.test_url = url.set(database=database_name)
        cls.engine = create_engine(
            cls.test_url, poolclass=pool.NullPool, connect_args={"connect_timeout": 10}
        )
        cls.addClassCleanup(cls.engine.dispose)

    def migrate(self, direction: str, revision: str) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                str(BACKEND / "alembic.ini"),
                direction,
                revision,
            ],
            env={
                **os.environ,
                "DATABASE_URL": self.test_url.render_as_string(hide_password=False),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def create_user(self, connection: Connection) -> UUID:
        return connection.execute(
            text(
                "INSERT INTO users (email, name, provider) "
                "VALUES (:email, 'Test User', 'test') RETURNING id"
            ),
            {"email": f"{uuid4().hex}@example.test"},
        ).scalar_one()

    def create_expense(
        self, connection: Connection, user_id: UUID, key: str | None = None
    ) -> UUID:
        return connection.execute(
            text(
                "INSERT INTO expenses "
                "(user_id, amount, category, date, idempotency_key) "
                "VALUES (:user_id, 12.34, 'Food', DATE '2026-01-01', :key) RETURNING id"
            ),
            {"user_id": user_id, "key": key},
        ).scalar_one()

    def assert_rejected(
        self,
        connection: Connection,
        statement: str,
        parameters: dict[str, object],
        sqlstate: str,
    ) -> None:
        with self.assertRaises(DBAPIError) as raised:
            with connection.begin_nested():
                connection.execute(text(statement), parameters)
        self.assertEqual(getattr(raised.exception.orig, "sqlstate", None), sqlstate)

    def test_00_upgrade_downgrade_and_reupgrade(self) -> None:
        self.migrate("upgrade", "head")
        self.migrate("upgrade", "head")
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
                "0001",
            )
            self.assertTrue({"users", "expenses"} <= set(inspect(connection).get_table_names()))
            indexes = inspect(connection).get_indexes("expenses")
            self.assertTrue(
                any(index["column_names"] == ["user_id"] for index in indexes)
            )
        self.migrate("downgrade", "base")
        with self.engine.connect() as connection:
            self.assertFalse({"users", "expenses"} & set(inspect(connection).get_table_names()))
            self.assertFalse(
                connection.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'expense_category')")
                ).scalar_one()
            )
            self.assertIsNone(
                connection.execute(
                    text("SELECT to_regprocedure('set_expense_updated_at()')")
                ).scalar_one()
            )
            self.assertEqual(
                connection.execute(text("SELECT count(*) FROM alembic_version")).scalar_one(),
                0,
            )
        self.migrate("upgrade", "head")

    def test_defaults_and_exact_amount(self) -> None:
        with self.engine.begin() as connection:
            user_id = self.create_user(connection)
            expense_id = self.create_expense(connection, user_id)
            self.assertEqual(user_id.version, 4)
            self.assertEqual(expense_id.version, 4)
            expense = connection.execute(
                text("SELECT * FROM expenses WHERE id = :id"), {"id": expense_id}
            ).mappings().one()
            self.assertEqual(expense["amount"], Decimal("12.34"))
            self.assertEqual(expense["date"], date(2026, 1, 1))
            self.assertIsNone(expense["description"])
            self.assertIsNone(expense["idempotency_key"])
            self.assertIsNotNone(expense["created_at"].tzinfo)
            self.assertEqual(expense["created_at"], expense["updated_at"])
            self.assertIsNotNone(
                connection.execute(
                    text("SELECT created_at FROM users WHERE id = :id"), {"id": user_id}
                ).scalar_one().tzinfo
            )

    def test_idempotency_is_per_user_and_nullable(self) -> None:
        with self.engine.begin() as connection:
            user_id = self.create_user(connection)
            other_user = self.create_user(connection)
            self.create_expense(connection, user_id, "request-1")
            self.assert_rejected(
                connection,
                "INSERT INTO expenses (user_id, amount, category, date, idempotency_key) "
                "VALUES (:user_id, 20, 'Food', CURRENT_DATE, 'request-1')",
                {"user_id": user_id},
                "23505",
            )
            self.create_expense(connection, other_user, "request-1")
            self.create_expense(connection, user_id)
            self.create_expense(connection, user_id)
            self.assertEqual(
                connection.execute(
                    text("SELECT count(*) FROM expenses WHERE user_id = :id"),
                    {"id": user_id},
                ).scalar_one(),
                3,
            )

    def test_expense_route_persists_and_replays_idempotency_key(self) -> None:
        with self.engine.begin() as connection:
            first_user_id = self.create_user(connection)
            second_user_id = self.create_user(connection)

        current_user_id = first_user_id

        async def authenticated_user() -> UUID:
            return current_user_id

        app = create_app()
        app.dependency_overrides[get_current_user] = authenticated_user
        database_url = self.test_url.render_as_string(hide_password=False)
        with patch.dict(os.environ, {"DATABASE_URL": database_url}):
            with TestClient(
                app, backend_options={"loop_factory": asyncio.SelectorEventLoop}
            ) as client:
                created = client.post(
                    "/expenses",
                    json={
                        "amount": "12.34",
                        "category": "Food",
                        "description": "Lunch",
                        "date": "2026-12-20",
                    },
                    headers={"Idempotency-Key": "request-1"},
                )
                replayed = client.post(
                    "/expenses",
                    json={
                        "amount": "99.99",
                        "category": "Travel",
                        "date": "2026-12-21",
                    },
                    headers={"Idempotency-Key": "request-1"},
                )
                current_user_id = second_user_id
                other_users_expense = client.post(
                    "/expenses",
                    json={"amount": "7.00", "category": "Food", "date": "2026-12-20"},
                    headers={"Idempotency-Key": "request-1"},
                )

        self.assertEqual(created.status_code, 201)
        self.assertEqual(replayed.status_code, 200)
        self.assertEqual(replayed.json(), created.json())
        self.assertEqual(other_users_expense.status_code, 201)
        self.assertNotEqual(other_users_expense.json()["id"], created.json()["id"])
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.execute(
                    text(
                        "SELECT count(*) FROM expenses "
                        "WHERE user_id = :user_id AND idempotency_key = 'request-1'"
                    ),
                    {"user_id": first_user_id},
                ).scalar_one(),
                1,
            )

    def test_expense_reads_filter_and_aggregate_only_the_owners_rows(self) -> None:
        with self.engine.begin() as connection:
            owner = self.create_user(connection)
            other_user = self.create_user(connection)
            rows = [
                (owner, "12.34", "Food", "2026-12-01", "Lunch"),
                (owner, "7.66", "Food", "2026-12-15", "Dinner"),
                (owner, "5.50", "Travel", "2026-12-31", "Train"),
                (owner, "100.00", "Food", "2026-11-30", "Previous month"),
                (owner, "200.00", "Food", "2025-12-31", "Previous year"),
                (other_user, "300.00", "Food", "2026-12-15", "Other user"),
            ]
            connection.execute(
                text(
                    "INSERT INTO expenses (user_id, amount, category, date, description) "
                    "VALUES (:user_id, :amount, CAST(:category AS expense_category), :date, :description)"
                ),
                [
                    {
                        "user_id": user_id,
                        "amount": Decimal(amount),
                        "category": category,
                        "date": date.fromisoformat(expense_date),
                        "description": description,
                    }
                    for user_id, amount, category, expense_date, description in rows
                ],
            )

        async def authenticated_user() -> UUID:
            return owner

        app = create_app()
        app.dependency_overrides[get_current_user] = authenticated_user
        with patch.dict(os.environ, {"DATABASE_URL": self.test_url.render_as_string(hide_password=False)}):
            with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
                cases = [
                    ("", ["Train", "Dinner", "Lunch", "Previous month", "Previous year"]),
                    ("?year=2026", ["Train", "Dinner", "Lunch", "Previous month"]),
                    ("?year=2026&month=12", ["Train", "Dinner", "Lunch"]),
                    ("?start_date=2026-12-01&end_date=2026-12-15", ["Dinner", "Lunch"]),
                    ("?year=2026&month=12&category=Food", ["Dinner", "Lunch"]),
                ]
                for query, descriptions in cases:
                    with self.subTest(query=query):
                        response = client.get("/expenses" + query)
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertEqual([row["description"] for row in response.json()], descriptions)

                summary = client.get("/expenses/summary?year=2026&month=12")
                self.assertEqual(summary.status_code, 200, summary.text)
                self.assertEqual(summary.json()["total_spend"], "25.50")
                self.assertCountEqual(
                    summary.json()["category_totals"],
                    [{"category": "Food", "total": "20.00"}, {"category": "Travel", "total": "5.50"}],
                )
                empty = client.get("/expenses/summary?year=2026&month=12&category=Fees")
                self.assertEqual(empty.status_code, 200, empty.text)
                self.assertEqual(empty.json(), {"total_spend": "0", "category_totals": []})

    def test_expense_writes_persist_and_hide_missing_or_unowned_rows(self) -> None:
        with self.engine.begin() as connection:
            owner = self.create_user(connection)
            other_user = self.create_user(connection)
            expense_id = self.create_expense(connection, owner)
            other_expense_id = self.create_expense(connection, other_user)

        async def authenticated_user() -> UUID:
            return owner

        app = create_app()
        app.dependency_overrides[get_current_user] = authenticated_user
        payload = {"amount": "25.45", "category": "Travel", "date": "2026-12-21", "description": "Taxi"}
        with patch.dict(os.environ, {"DATABASE_URL": self.test_url.render_as_string(hide_password=False)}):
            with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
                for denied_id in (other_expense_id, uuid4()):
                    path = f"/expenses/{denied_id}"
                    for response in (client.put(path, json=payload), client.delete(path)):
                        self.assertEqual(response.status_code, 404, response.text)
                        self.assertEqual(response.json(), {"detail": "Expense not found."})

                path = f"/expenses/{expense_id}"
                updated = client.put(path, json=payload)
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json(), {"id": str(expense_id), **payload})
                self.assertEqual(client.get("/expenses").json(), [updated.json()])

                deleted = client.delete(path)
                self.assertEqual(deleted.status_code, 204, deleted.text)
                self.assertEqual(deleted.content, b"")
                self.assertEqual(client.get("/expenses").json(), [])

        with self.engine.connect() as connection:
            untouched = connection.execute(
                text("SELECT amount FROM expenses WHERE id = :id"), {"id": other_expense_id}
            ).scalar_one()
            self.assertEqual(untouched, Decimal("12.34"))

    def test_primary_keys_email_and_owner_rules(self) -> None:
        with self.engine.begin() as connection:
            user_id = self.create_user(connection)
            expense_id = self.create_expense(connection, user_id)
            cases = [
                (
                    "INSERT INTO users (id, email, name, provider) "
                    "VALUES (:id, :email, 'Test User', 'test')",
                    {"id": user_id, "email": f"{uuid4().hex}@example.test"},
                    "23505",
                ),
                (
                    "INSERT INTO users (email, name, provider) "
                    "SELECT email, name, provider FROM users WHERE id = :id",
                    {"id": user_id},
                    "23505",
                ),
                ("INSERT INTO expenses SELECT * FROM expenses WHERE id = :id", {"id": expense_id}, "23505"),
                ("UPDATE expenses SET user_id = :owner WHERE id = :id", {"owner": uuid4(), "id": expense_id}, "23503"),
                ("DELETE FROM users WHERE id = :id", {"id": user_id}, "23503"),
            ]
            for statement, parameters, sqlstate in cases:
                with self.subTest(statement=statement):
                    self.assert_rejected(connection, statement, parameters, sqlstate)

    def test_required_fields_amount_and_categories(self) -> None:
        with self.engine.begin() as connection:
            user_id = self.create_user(connection)
            expense_id = self.create_expense(connection, user_id)
            for table, row_id, columns in [
                ("users", user_id, ("id", "email", "name", "provider", "created_at")),
                (
                    "expenses",
                    expense_id,
                    ("id", "user_id", "amount", "category", "date", "created_at"),
                ),
            ]:
                for column in columns:
                    with self.subTest(table=table, column=column):
                        self.assert_rejected(
                            connection,
                            f"UPDATE {table} SET {column} = NULL WHERE id = :id",
                            {"id": row_id},
                            "23502",
                        )
            for amount in (Decimal("0"), Decimal("-1")):
                with self.subTest(amount=amount):
                    self.assert_rejected(
                        connection,
                        "UPDATE expenses SET amount = :amount WHERE id = :id",
                        {"amount": amount, "id": expense_id},
                        "23514",
                    )
            self.assert_rejected(
                connection,
                "UPDATE expenses SET amount = 10000000000 WHERE id = :id",
                {"id": expense_id},
                "22003",
            )
            for category in ("Food", "Groceries", "Entertainment", "Travel", "Rent", "Fees", "Others"):
                with self.subTest(category=category):
                    actual = connection.execute(
                        text("UPDATE expenses SET category = :category WHERE id = :id RETURNING category"),
                        {"category": category, "id": expense_id},
                    ).scalar_one()
                    self.assertEqual(actual, category)
            self.assert_rejected(
                connection,
                "UPDATE expenses SET category = 'Invalid' WHERE id = :id",
                {"id": expense_id},
                "22P02",
            )

    def test_updated_at_advances_within_transaction(self) -> None:
        with self.engine.begin() as connection:
            user_id = self.create_user(connection)
            expense_id = self.create_expense(connection, user_id)
            original = connection.execute(
                text("SELECT created_at, updated_at FROM expenses WHERE id = :id"),
                {"id": expense_id},
            ).one()
            previous = original.updated_at
            for assignment in (
                "description = 'Edited'",
                "description = description",
                "updated_at = NULL",
            ):
                connection.execute(text("SELECT pg_sleep(0.01)"))
                updated = connection.execute(
                    text(
                        f"UPDATE expenses SET {assignment} WHERE id = :id "
                        "RETURNING created_at, updated_at"
                    ),
                    {"id": expense_id},
                ).one()
                self.assertEqual(updated.created_at, original.created_at)
                self.assertGreater(updated.updated_at, previous)
                previous = updated.updated_at
