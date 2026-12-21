import asyncio
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.app.database import get_session
from backend.app.dependencies import get_current_user
from backend.app.main import create_app


class AppTests(unittest.TestCase):
    test_user_id = UUID("00000000-0000-0000-0000-000000000001")

    def setUp(self) -> None:
        self.environment = patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://test:password@127.0.0.1:1/test"},
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.app = create_app()
        self.session = AsyncMock(spec=AsyncSession)
        self.session.execute.return_value = MagicMock()

        async def override_session() -> AsyncIterator[AsyncSession]:
            yield self.session

        self.app.dependency_overrides[get_session] = override_session

    def client(self) -> TestClient:
        return TestClient(
            self.app, backend_options={"loop_factory": asyncio.SelectorEventLoop}
        )

    def authorize_test_user(self) -> None:
        async def current_user() -> UUID:
            return self.test_user_id

        self.app.dependency_overrides[get_current_user] = current_user

    def test_create_expense_returns_created_record(self) -> None:
        self.authorize_test_user()
        self.session.execute.return_value.mappings.return_value.one_or_none.return_value = {
            "id": UUID("00000000-0000-0000-0000-000000000002"),
            "amount": Decimal("12.34"),
            "category": "Food",
            "description": "Lunch",
            "date": date(2026, 12, 20),
        }

        with self.client() as client:
            response = client.post(
                "/expenses",
                json={
                    "amount": "12.34",
                    "category": "Food",
                    "description": "Lunch",
                    "date": "2026-12-20",
                },
                headers={"Idempotency-Key": "expense-1"},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["id"], "00000000-0000-0000-0000-000000000002")
        self.assertEqual(response.json()["amount"], "12.34")
        self.assertEqual(response.json()["category"], "Food")
        self.assertEqual(response.json()["description"], "Lunch")
        self.assertEqual(response.json()["date"], "2026-12-20")
        self.session.commit.assert_awaited_once()

    def test_repeating_idempotency_key_returns_existing_record(self) -> None:
        self.authorize_test_user()
        existing_expense = {
            "id": UUID("00000000-0000-0000-0000-000000000002"),
            "amount": Decimal("12.34"),
            "category": "Food",
            "description": "Lunch",
            "date": date(2026, 12, 20),
        }
        inserted = MagicMock()
        inserted.mappings.return_value.one_or_none.return_value = None
        existing = MagicMock()
        existing.mappings.return_value.one_or_none.return_value = existing_expense
        self.session.execute.side_effect = [inserted, existing]

        with self.client() as client:
            response = client.post(
                "/expenses",
                json={
                    "amount": "99.99",
                    "category": "Travel",
                    "date": "2026-12-21",
                },
                headers={"Idempotency-Key": "expense-1"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], "00000000-0000-0000-0000-000000000002")
        self.assertEqual(response.json()["amount"], "12.34")
        self.session.commit.assert_not_awaited()
        self.assertEqual(self.session.execute.await_count, 2)

    def test_create_expense_rejects_invalid_fields(self) -> None:
        self.authorize_test_user()
        invalid_payloads = [
            {"amount": "0", "category": "Food", "date": "2026-12-20"},
            {"amount": "12.345", "category": "Food", "date": "2026-12-20"},
            {"amount": "12.34", "category": "Unknown", "date": "2026-12-20"},
            {"amount": "12.34", "category": "Food", "date": "not-a-date"},
            {"amount": "12.34", "category": "Food", "description": [], "date": "2026-12-20"},
            {"category": "Food", "date": "2026-12-20"},
        ]

        with self.client() as client:
            for payload in invalid_payloads:
                with self.subTest(payload=payload):
                    response = client.post("/expenses", json=payload)
                    self.assertEqual(response.status_code, 422)

        self.session.execute.assert_not_awaited()

    def test_create_expense_requires_authentication(self) -> None:
        with self.client() as client:
            response = client.post(
                "/expenses",
                json={"amount": "12.34", "category": "Food", "date": "2026-12-20"},
            )

        self.assertEqual(response.status_code, 401)
        self.session.execute.assert_not_awaited()

    def test_health_awaits_database_without_authentication(self) -> None:
        with self.client() as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "database": "ok"})
        self.session.execute.assert_awaited_once()
        statement = self.session.execute.call_args.args[0]
        self.assertEqual(str(statement), "SELECT 1")
        self.session.execute.return_value.scalar_one.assert_called_once_with()

    def test_database_failures_are_unavailable_without_leaking_details(self) -> None:
        secret = "sensitive connection details"
        for error in (OperationalError("SELECT 1", {}, Exception(secret)), TimeoutError(secret)):
            with self.subTest(error=type(error).__name__):
                self.session.execute.side_effect = error
                with self.assertLogs("backend.app.main", level="WARNING") as logs:
                    with self.client() as client:
                        response = client.get("/health")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "Database unavailable."})
                self.assertNotIn(secret, response.text)
                self.assertNotIn(secret, "\n".join(logs.output))

    def test_docs_and_openapi_are_public(self) -> None:
        with self.client() as client:
            docs = client.get("/docs")
            schema = client.get("/openapi.json")
        self.assertEqual(docs.status_code, 200)
        self.assertIn("swagger-ui", docs.text)
        self.assertEqual(schema.status_code, 200)
        self.assertIn("/health", schema.json()["paths"])
        self.session.execute.assert_not_awaited()

    def test_auth_placeholder_rejects_even_a_supplied_identity(self) -> None:
        @self.app.get("/protected")
        async def protected(user_id: UUID = Depends(get_current_user)) -> dict[str, str]:
            return {"user_id": str(user_id)}

        with self.client() as client:
            for headers in ({}, {"Authorization": "Bearer fake", "X-User-Id": str(UUID(int=1))}):
                with self.subTest(headers=headers):
                    response = client.get("/protected", headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.json(),
                        {"detail": "Authentication is not implemented yet."},
                    )

    def test_engine_is_disposed_when_application_shuts_down(self) -> None:
        with patch.object(AsyncEngine, "dispose", new_callable=AsyncMock) as dispose:
            with self.client() as client:
                self.assertEqual(client.get("/docs").status_code, 200)
                dispose.assert_not_awaited()
            dispose.assert_awaited_once()

    def test_missing_configuration_prevents_startup(self) -> None:
        with patch.dict(os.environ, {"DATABASE_URL": ""}):
            with self.assertRaisesRegex(RuntimeError, "Set DATABASE_URL"):
                with self.client():
                    self.fail("Startup should reject missing database configuration.")

    def test_sessions_are_separate_and_closed_after_requests(self) -> None:
        self.app.dependency_overrides.clear()
        sessions = [AsyncMock(spec=AsyncSession), AsyncMock(spec=AsyncSession)]
        contexts = [MagicMock(), MagicMock()]
        for context, session in zip(contexts, sessions):
            context.__aenter__ = AsyncMock(return_value=session)
            context.__aexit__ = AsyncMock(return_value=False)
            session.execute.return_value = MagicMock()
        with self.client() as client:
            self.app.state.session_factory = MagicMock(side_effect=contexts)
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/health").status_code, 200)
        for context, session in zip(contexts, sessions):
            session.execute.assert_awaited_once()
            context.__aexit__.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
