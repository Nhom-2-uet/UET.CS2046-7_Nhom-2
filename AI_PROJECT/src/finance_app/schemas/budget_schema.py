from typing import Literal

from pydantic import BaseModel, Field


class BudgetAllocation(BaseModel):
    category: str
    priority_weight: int = Field(ge=1, le=10)
    rationale: str


class BudgetPlanProposal(BaseModel):
    allocations: list[BudgetAllocation]
    explanation: str


class BudgetAdjustmentOperation(BaseModel):
    operation: Literal["set", "increase", "decrease"]
    category: str
    amount_vnd: int = Field(ge=1)


class BudgetAdjustmentRequest(BaseModel):
    operations: list[BudgetAdjustmentOperation]
    clarification: str | None = None
