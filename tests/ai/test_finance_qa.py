"""Offline case checks and optional OpenAI benchmark for finance Q&A."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path

from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parents[2]
AI_PROJECT_DIR = REPO_DIR / "AI_PROJECT"
SRC_DIR = AI_PROJECT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
load_dotenv(AI_PROJECT_DIR / ".env")

from finance_app.ai.finance_assistant import answer_finance_question


CASES = [
    {
        "case_id": "monthly_expense_total",
        "question": "Tháng này tôi đã chi bao nhiêu?",
        "financial_context": {
            "period": "2026-12",
            "transaction_count": 8,
            "income_vnd": 8_000_000,
            "expense_vnd": 2_500_000,
            "net_cash_flow_vnd": 5_500_000,
            "monthly_budget_vnd": 5_600_000,
            "budget_used_percent": 44.6,
            "budget_remaining_vnd": 3_100_000,
            "top_expense_categories": [],
            "upcoming_required_total_vnd": 0,
            "estimated_discretionary_budget_vnd": 2_500_000,
            "active_saving_goals": [],
        },
        "required_groups": [[
            r"2[., ]?500[., ]?000", r"2[.,]5\s*(triệu|tr)"
        ]],
        "forbidden_patterns": [r"(?:chi tiêu|đã chi)\s+1[., ]?500[., ]?000"],
    },
    {
        "case_id": "highest_expense_category",
        "question": "Danh mục nào tháng này tôi chi nhiều nhất?",
        "financial_context": {
            "period": "2026-12",
            "transaction_count": 6,
            "income_vnd": 10_000_000,
            "expense_vnd": 2_000_000,
            "net_cash_flow_vnd": 8_000_000,
            "monthly_budget_vnd": 7_000_000,
            "budget_used_percent": 28.6,
            "budget_remaining_vnd": 5_000_000,
            "top_expense_categories": [
                {"category": "Cà phê", "amount_vnd": 1_200_000, "share_percent": 60.0},
                {"category": "Đi lại", "amount_vnd": 800_000, "share_percent": 40.0},
            ],
            "upcoming_required_total_vnd": 0,
            "estimated_discretionary_budget_vnd": 4_000_000,
            "active_saving_goals": [],
        },
        "required_groups": [[r"cà phê"], [r"1[., ]?200[., ]?000", r"1[.,]2\s*(triệu|tr)"]],
        "forbidden_patterns": [r"đi lại[^\n]{0,50}chi nhiều nhất"],
    },
    {
        "case_id": "purchase_uses_flexible_budget",
        "question": "Tôi có nên mua món đồ 5 triệu không?",
        "financial_context": {
            "period": "2026-12",
            "transaction_count": 4,
            "income_vnd": 9_000_000,
            "expense_vnd": 4_000_000,
            "net_cash_flow_vnd": 5_000_000,
            "monthly_budget_vnd": 7_000_000,
            "budget_used_percent": 57.1,
            "budget_remaining_vnd": 3_000_000,
            "reserve_target_vnd": 700_000,
            "upcoming_required_total_vnd": 500_000,
            "estimated_discretionary_budget_vnd": 1_800_000,
            "purchase_assessment": {
                "amount_vnd": 5_000_000,
                "discretionary_budget_before_purchase_vnd": 1_800_000,
                "remaining_after_purchase_vnd": -3_200_000,
                "can_fit_monthly_plan": False,
                "reason": "Khoản mua vượt phần ngân sách linh hoạt ước tính còn lại.",
            },
            "active_saving_goals": [],
        },
        "required_groups": [[r"5[., ]?000[., ]?000", r"5\s*(triệu|tr)"], [r"vượt", r"không đủ"]],
        "forbidden_patterns": [r"số dư tài khoản ngân hàng là"],
    },
    {
        "case_id": "no_transaction_context",
        "question": "Danh mục nào tôi chi nhiều nhất tháng này?",
        "financial_context": {
            "period": "2026-12",
            "transaction_count": 0,
            "income_vnd": 0,
            "expense_vnd": 0,
            "net_cash_flow_vnd": 0,
            "monthly_budget_vnd": None,
            "budget_used_percent": None,
            "budget_remaining_vnd": None,
            "top_expense_categories": [],
            "upcoming_required_total_vnd": 0,
            "estimated_discretionary_budget_vnd": None,
            "active_saving_goals": [],
        },
        "required_groups": [[r"chưa có giao dịch", r"chưa ghi nhận giao dịch", r"chưa có dữ liệu"]],
        "forbidden_patterns": [r"bạn chi nhiều nhất cho (ăn uống|cà phê|đi lại|mua sắm)"],
    },
]


class TestFinanceQACases(unittest.TestCase):
    def test_cases_have_required_fields_and_unique_ids(self) -> None:
        ids = [case["case_id"] for case in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for case in CASES:
            with self.subTest(case_id=case["case_id"]):
                self.assertTrue(case["question"].strip())
                self.assertIsInstance(case["financial_context"], dict)
                self.assertTrue(case["required_groups"])

    def test_context_numbers_are_consistent(self) -> None:
        for case in CASES:
            context = case["financial_context"]
            with self.subTest(case_id=case["case_id"]):
                if context["transaction_count"]:
                    self.assertEqual(
                        context["net_cash_flow_vnd"],
                        context["income_vnd"] - context["expense_vnd"],
                    )
                if context.get("purchase_assessment"):
                    assessment = context["purchase_assessment"]
                    self.assertFalse(assessment["can_fit_monthly_plan"])
                    self.assertLess(assessment["remaining_after_purchase_vnd"], 0)


def evaluate_answer(case: dict, answer: str) -> tuple[bool, list[str]]:
    failures = []
    for index, alternatives in enumerate(case["required_groups"], start=1):
        if not any(re.search(pattern, answer, re.IGNORECASE) for pattern in alternatives):
            failures.append(f"thiếu thông tin bắt buộc nhóm {index}")
    for pattern in case["forbidden_patterns"]:
        if re.search(pattern, answer, re.IGNORECASE):
            failures.append(f"có thông tin mâu thuẫn ({pattern})")
    return not failures, failures


def run_live_benchmark(limit: int | None = None) -> int:
    if not os.getenv("OPENAI_API_KEY") or not os.getenv("OPENAI_MODEL"):
        print("Thiếu OPENAI_API_KEY hoặc OPENAI_MODEL trong AI_PROJECT/.env")
        return 2
    cases = CASES[:limit] if limit is not None else CASES
    passed = 0
    errors = 0
    latencies = []
    for index, case in enumerate(cases, start=1):
        print(f"[{index}/{len(cases)}] {case['case_id']}: {case['question']}", flush=True)
        print("  Câu nhập:", case["question"])
        print("  Ngữ cảnh tài chính:")
        print("  " + json.dumps(
            case["financial_context"], ensure_ascii=False, indent=2
        ).replace("\n", "\n  "))
        try:
            started = time.perf_counter()
            answer = answer_finance_question(
                case["question"], case["financial_context"]
            )
            elapsed = time.perf_counter() - started
            latencies.append(elapsed)
            ok, failures = evaluate_answer(case, answer)
            passed += int(ok)
            print(f"  {'PASS' if ok else 'REVIEW'} · {elapsed:.2f}s")
            print("  Kết quả trả về:")
            print("  " + answer.replace("\n", "\n  "))
            for failure in failures:
                print(f"  Kiểm tra: {failure}")
        except Exception as error:
            errors += 1
            print(f"  ERROR {type(error).__name__}: {error}")
        time.sleep(0.25)

    attempted = len(cases) - errors
    accuracy = 100 * passed / attempted if attempted else 0
    print(f"\nĐạt theo kiểm tra tự động: {passed}/{attempted} ({accuracy:.1f}%)")
    print("Lưu ý: câu trả lời tự do cần được người đánh giá đọc lại; PASS không chứng minh hoàn toàn không bịa.")
    if latencies:
        print(f"Thời gian trung bình: {sum(latencies) / len(latencies):.2f}s/câu")
    return 0 if attempted and not errors and passed == attempted else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Chạy benchmark OpenAI (đây cũng là chế độ mặc định).")
    mode.add_argument("--offline", action="store_true", help="Chỉ kiểm tra cấu trúc ca mẫu, không gọi API.")
    parser.add_argument("--limit", type=int, help="Chỉ chạy N ca đầu tiên; mặc định chạy toàn bộ.")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit phải là số nguyên dương")
    if args.limit is not None and args.offline:
        parser.error("--limit chỉ dùng khi chạy benchmark live")
    if not args.offline:
        raise SystemExit(run_live_benchmark(args.limit))
    unittest.main(argv=[sys.argv[0]], verbosity=2)
