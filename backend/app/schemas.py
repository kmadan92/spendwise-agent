from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field


ExpenseCategory = Literal[
    "Food",
    "Groceries",
    "Entertainment",
    "Travel",
    "Rent",
    "Fees",
    "Others",
]


class ExpenseCreate(BaseModel):
    amount: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    category: ExpenseCategory
    description: str | None = None
    date: date


class ExpenseResponse(BaseModel):
    id: UUID
    amount: Decimal
    category: ExpenseCategory
    description: str | None
    date: date


class ExpenseCategoryTotal(BaseModel):
    category: ExpenseCategory
    total: Decimal


class ExpenseSummary(BaseModel):
    total_spend: Decimal
    category_totals: list[ExpenseCategoryTotal]
