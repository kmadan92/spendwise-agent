import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
import logging
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import get_database_url
from .database import get_session
from .dependencies import get_current_user
from .schemas import (
    ExpenseCategory,
    ExpenseCategoryTotal,
    ExpenseCreate,
    ExpenseResponse,
    ExpenseSummary,
)


logger = logging.getLogger(__name__)


def _expense_filters(
    *,
    month: int | None,
    year: int | None,
    start_date: date | None,
    end_date: date | None,
    category: ExpenseCategory | None,
) -> tuple[str, dict[str, object]]:
    if month is not None and year is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="year is required when month is provided.",
        )
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date.",
        )

    predicates: list[str] = []
    parameters: dict[str, object] = {}
    if month is not None:
        predicates.append("EXTRACT(MONTH FROM date) = :month")
        parameters["month"] = month
    if year is not None:
        predicates.append("EXTRACT(YEAR FROM date) = :year")
        parameters["year"] = year
    if start_date is not None:
        predicates.append("date >= :start_date")
        parameters["start_date"] = start_date
    if end_date is not None:
        predicates.append("date <= :end_date")
        parameters["end_date"] = end_date
    if category is not None:
        predicates.append("category = CAST(:category AS expense_category)")
        parameters["category"] = category
    return "".join(f" AND {predicate}" for predicate in predicates), parameters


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

    @application.get("/expenses", response_model=list[ExpenseResponse])
    async def list_expenses(
        session: Annotated[AsyncSession, Depends(get_session)],
        user_id: Annotated[UUID, Depends(get_current_user)],
        month: Annotated[int | None, Query(ge=1, le=12)] = None,
        year: Annotated[int | None, Query(ge=1, le=9999)] = None,
        start_date: date | None = None,
        end_date: date | None = None,
        category: ExpenseCategory | None = None,
    ) -> list[ExpenseResponse]:
        filters, parameters = _expense_filters(
            month=month,
            year=year,
            start_date=start_date,
            end_date=end_date,
            category=category,
        )
        result = await session.execute(
            text(
                """
                SELECT id, amount, category::text AS category, description, date
                FROM expenses
                WHERE user_id = :user_id
                """
                + filters
                + " ORDER BY date DESC, id DESC"
            ),
            {"user_id": user_id, **parameters},
        )
        return [
            ExpenseResponse.model_validate(row)
            for row in result.mappings().all()
        ]

    @application.get("/expenses/summary", response_model=ExpenseSummary)
    async def expense_summary(
        session: Annotated[AsyncSession, Depends(get_session)],
        user_id: Annotated[UUID, Depends(get_current_user)],
        month: Annotated[int | None, Query(ge=1, le=12)] = None,
        year: Annotated[int | None, Query(ge=1, le=9999)] = None,
        start_date: date | None = None,
        end_date: date | None = None,
        category: ExpenseCategory | None = None,
    ) -> ExpenseSummary:
        filters, parameters = _expense_filters(
            month=month,
            year=year,
            start_date=start_date,
            end_date=end_date,
            category=category,
        )
        result = await session.execute(
            text(
                """
                SELECT category::text AS category, SUM(amount) AS total,
                       SUM(SUM(amount)) OVER () AS total_spend
                FROM expenses
                WHERE user_id = :user_id
                """
                + filters
                + " GROUP BY category ORDER BY category"
            ),
            {"user_id": user_id, **parameters},
        )
        rows = result.mappings().all()
        return ExpenseSummary(
            total_spend=rows[0]["total_spend"] if rows else Decimal("0"),
            category_totals=[ExpenseCategoryTotal.model_validate(row) for row in rows],
        )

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

    @application.put("/expenses/{expense_id}", response_model=ExpenseResponse)
    async def update_expense(
        expense_id: UUID,
        expense: ExpenseCreate,
        session: Annotated[AsyncSession, Depends(get_session)],
        user_id: Annotated[UUID, Depends(get_current_user)],
    ) -> ExpenseResponse:
        result = await session.execute(
            text(
                """
                UPDATE expenses
                SET amount = :amount,
                    category = CAST(:category AS expense_category),
                    description = :description,
                    date = :date
                WHERE id = :expense_id AND user_id = :user_id
                RETURNING id, amount, category::text AS category, description, date
                """
            ),
            {
                "expense_id": expense_id,
                "user_id": user_id,
                "amount": expense.amount,
                "category": expense.category,
                "description": expense.description,
                "date": expense.date,
            },
        )
        updated_expense = result.mappings().one_or_none()
        if updated_expense is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Expense not found.",
            )
        await session.commit()
        return ExpenseResponse.model_validate(updated_expense)

    @application.delete("/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_expense(
        expense_id: UUID,
        session: Annotated[AsyncSession, Depends(get_session)],
        user_id: Annotated[UUID, Depends(get_current_user)],
    ) -> Response:
        result = await session.execute(
            text(
                "DELETE FROM expenses WHERE id = :expense_id AND user_id = :user_id "
                "RETURNING id"
            ),
            {"expense_id": expense_id, "user_id": user_id},
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Expense not found.",
            )
        await session.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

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
