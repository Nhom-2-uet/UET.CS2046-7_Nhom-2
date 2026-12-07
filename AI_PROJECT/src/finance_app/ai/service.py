"""Backward-compatible exports for AI capabilities."""

from finance_app.ai.transaction_extractor import extract_with_openai
from finance_app.ai.budget_planner import (
    parse_budget_adjustment,
    propose_category_budget,
)
from finance_app.ai.finance_assistant import (
    answer_finance_question,
    explain_finance_result,
    generate_budget_commentary,
    generate_unusual_transaction_advice,
)

__all__ = [
    "extract_with_openai",
    "propose_category_budget",
    "parse_budget_adjustment",
    "explain_finance_result",
    "generate_budget_commentary",
    "generate_unusual_transaction_advice",
    "answer_finance_question",
]
