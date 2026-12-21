import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import get_database_url
from .database import get_session
from .dependencies import get_current_user
from .schemas import ExpenseCreate, ExpenseResponse


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    engine = create_async_engine(
        get_database_url(),
        pool_size=5,
        max_overflow=5,
        pool_timeout=5,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=10000"},
    )
    app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield
    finally:
        await engine.dispose()


def create_app() -> FastAPI:
    application = FastAPI(title="Spendwise API", lifespan=lifespan)

    @application.post(
        "/expenses",
        response_model=ExpenseResponse,
        status_code=status.HTTP_201_CREATED,
        responses={200: {"model": ExpenseResponse, "description": "Existing expense replayed"}},
    )
    async def create_expense(
        expense: ExpenseCreate,
        response: Response,
        session: Annotated[AsyncSession, Depends(get_session)],
        user_id: Annotated[UUID, Depends(get_current_user)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> ExpenseResponse:
        result = await session.execute(
            text(
                """
                INSERT INTO expenses
                    (user_id, amount, category, description, date, idempotency_key)
                VALUES
                    (:user_id, :amount, CAST(:category AS expense_category),
                     :description, :date, :idempotency_key)
                ON CONFLICT (user_id, idempotency_key)
                    WHERE idempotency_key IS NOT NULL
                    DO NOTHING
                RETURNING id, amount, category::text AS category, description, date
                """
            ),
            {
                "user_id": user_id,
                "amount": expense.amount,
                "category": expense.category,
                "description": expense.description,
                "date": expense.date,
                "idempotency_key": idempotency_key,
            },
        )
        created_expense = result.mappings().one_or_none()

        if created_expense is None:
            if idempotency_key is None:
                raise RuntimeError("Expense insert returned no row without an idempotency conflict.")

            result = await session.execute(
                text(
                    """
                    SELECT id, amount, category::text AS category, description, date
                    FROM expenses
                    WHERE user_id = :user_id AND idempotency_key = :idempotency_key
                    """
                ),
                {"user_id": user_id, "idempotency_key": idempotency_key},
            )
            created_expense = result.mappings().one_or_none()
            if created_expense is None:
                raise RuntimeError("Conflicting expense was not found for its idempotency key.")
            response.status_code = status.HTTP_200_OK
        else:
            await session.commit()

        return ExpenseResponse.model_validate(created_expense)

    @application.get("/health", responses={503: {"description": "Database unavailable"}})
    async def health(
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, str]:
        try:
            async with asyncio.timeout(10):
                result = await session.execute(text("SELECT 1"))
                result.scalar_one()
        except (SQLAlchemyError, TimeoutError) as exc:
            logger.warning("Database health check failed (%s).", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database unavailable.",
            ) from None
        return {"status": "ok", "database": "ok"}

    return application


app = create_app()
