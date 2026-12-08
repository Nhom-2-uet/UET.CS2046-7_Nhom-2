"""Offline case checks and optional OpenAI benchmark for AI budget planning."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parents[2]
AI_PROJECT_DIR = REPO_DIR / "AI_PROJECT"
SRC_DIR = AI_PROJECT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
load_dotenv(AI_PROJECT_DIR / ".env")

from finance_app.services.application_service import execute


CATEGORIES = ["Ăn uống", "Tiền trọ", "Cà phê", "Đi lại", "Học tập", "Khác"]
CASES = [
    {
        "case_id": "food_priority_and_fixed_rent",
        "income_vnd": 20_000_000,
        "budget_percent": 70,
        "description": "Phần lớn dành cho đồ ăn; tiền trọ 4 triệu mỗi tháng.",
        "fixed_expenses": {"Tiền trọ": 4_000_000},
        "priority_category": "Ăn uống",
    },
    {
        "case_id": "multiple_fixed_monthly_costs",
        "income_vnd": 18_000_000,
        "budget_percent": 80,
        "description": "Tiền trọ 3 triệu mỗi tháng, tiền điện nước 500k mỗi tháng.",
        "fixed_expenses": {"Tiền trọ": 3_000_000, "Khác": 500_000},
        "priority_category": None,
    },
    {
        "case_id": "income_explicit_in_description",
        "income_vnd": 15_000_000,
        "budget_percent": 70,
        "description": "Thu nhập mỗi tháng 12 triệu; tiền trọ 2 triệu mỗi tháng.",
        "fixed_expenses": {"Tiền trọ": 2_000_000},
        "expected_income_vnd": 12_000_000,
        "priority_category": None,
    },
]


class TestBudgetPlannerCases(unittest.TestCase):
    def test_cases_have_unique_ids_and_valid_inputs(self) -> None:
        ids = [case["case_id"] for case in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for case in CASES:
            with self.subTest(case_id=case["case_id"]):
                self.assertGreater(case["income_vnd"], 0)
                self.assertGreaterEqual(case["budget_percent"], 1)
                self.assertLessEqual(case["budget_percent"], 100)
                self.assertTrue(case["description"].strip())

    def test_expected_fixed_costs_fit_the_requested_cap(self) -> None:
        for case in CASES:
            cap = case.get("expected_income_vnd", case["income_vnd"]) * case["budget_percent"] // 100
            fixed_total = sum(case["fixed_expenses"].values())
            with self.subTest(case_id=case["case_id"]):
                self.assertLessEqual(fixed_total, cap)
                self.assertTrue(set(case["fixed_expenses"]).issubset(CATEGORIES))


def run_case(case: dict) -> tuple[dict, list[str]]:
    categories = [{"name": name} for name in CATEGORIES]
    with patch(
        "finance_app.services.application_service.get_categories",
        return_value=categories,
    ):
        result = execute(
            "budget.plan.generate",
            {
                "user_id": 1,
                "monthly_net_income_vnd": case["income_vnd"],
                "monthly_budget_percent": case["budget_percent"],
                "lifestyle_description": case["description"],
                "fixed_monthly_expenses": [],
            },
        )

    failures = []
    if result.get("invalid_instruction"):
        return result, [result.get("message", "Đề xuất bị từ chối.")]
    allocations = result.get("allocations", [])
    by_category = {item["category"]: item for item in allocations}
    if len(by_category) != len(allocations):
        failures.append("danh mục đầu ra bị lặp")
    if set(by_category) != set(CATEGORIES):
        failures.append("danh sách danh mục đầu ra không khớp danh mục cho phép")
    if any(item["category"] not in CATEGORIES for item in allocations):
        failures.append("AI trả danh mục ngoài danh sách cho phép")

    expected_income = case.get("expected_income_vnd", case["income_vnd"])
    if result.get("monthly_net_income_vnd") != expected_income:
        failures.append("thu nhập đầu ra không đúng")
    cap = expected_income * case["budget_percent"] // 100
    if result.get("spending_cap_vnd") != cap:
        failures.append("trần ngân sách không đúng")
    total = sum(int(item.get("amount_vnd", -1)) for item in allocations)
    if total != result.get("allocated_vnd"):
        failures.append("tổng phân bổ không khớp allocated_vnd")
    if total > cap:
        failures.append("tổng phân bổ vượt trần ngân sách")
    for category, expected_amount in case["fixed_expenses"].items():
        if by_category.get(category, {}).get("amount_vnd") != expected_amount:
            failures.append(f"khoản cố định {category} không được giữ đúng số tiền")

    priority = case.get("priority_category")
    if priority and priority in by_category:
        other_variable = [
            item["amount_vnd"] for name, item in by_category.items()
            if name != priority and name not in case["fixed_expenses"]
        ]
        if other_variable and by_category[priority]["amount_vnd"] <= max(other_variable):
            failures.append(f"danh mục ưu tiên {priority} không được phân bổ cao nhất")
    return result, failures


def run_live_benchmark(limit: int | None = None) -> int:
    if not os.getenv("OPENAI_API_KEY") or not os.getenv("OPENAI_MODEL"):
        print("Thiếu OPENAI_API_KEY hoặc OPENAI_MODEL trong AI_PROJECT/.env")
        return 2

    cases = CASES[:limit] if limit is not None else CASES
    passed = 0
    errors = 0
    latencies = []
    for index, case in enumerate(cases, start=1):
        print(f"[{index}/{len(cases)}] {case['case_id']}: {case['description']}", flush=True)
        print(f"  Câu nhập: {case['description']}")
        print(
            "  Thông tin đầu vào: "
            f"thu nhập {case['income_vnd']:,}đ/tháng, "
            f"tỷ lệ ngân sách {case['budget_percent']}%, "
            f"danh mục {', '.join(CATEGORIES)}"
        )
        print(
            "  Khoản cố định kỳ vọng: "
            + json.dumps(case["fixed_expenses"], ensure_ascii=False)
        )
        started = time.perf_counter()
        try:
            result, failures = run_case(case)
            elapsed = time.perf_counter() - started
            latencies.append(elapsed)
            passed += int(not failures)
            print(f"  {'PASS' if not failures else 'FAIL'} · {elapsed:.2f}s")
            print("  Kết quả trả về:")
            print("  " + json.dumps(result, ensure_ascii=False, indent=2).replace("\n", "\n  "))
            for failure in failures:
                print(f"  Kiểm tra: {failure}")
        except Exception as error:
            errors += 1
            print(f"  ERROR {type(error).__name__}: {error}")
        time.sleep(0.25)

    attempted = len(cases) - errors
    accuracy = 100 * passed / attempted if attempted else 0
    print(f"\nCa đạt mọi kiểm tra: {passed}/{attempted} ({accuracy:.1f}%)")
    print("Độ chính xác ưu tiên lối sống cần được đọc lại theo từng ca; phép chia và giới hạn được kiểm tra tự động.")
    if latencies:
        print(f"Thời gian trung bình: {sum(latencies) / len(latencies):.2f}s/ca")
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
