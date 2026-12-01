"""Interactive OpenAI extraction check and optional corpus benchmarks."""

from __future__ import annotations

import argparse
import json
import sys
import time
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
import os
from dotenv import load_dotenv
from openai import OpenAI

AI_PROJECT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(AI_PROJECT_DIR / ".env")
APP_DIR = AI_PROJECT_DIR / "APP"
for import_path in (str(APP_DIR), str(AI_PROJECT_DIR)):
    if import_path not in sys.path:
        sys.path.insert(0, import_path)

from APP.schemas.transaction_schema import TransactionList
from prompts.transaction_prompt import SYSTEM_INSTRUCTION

CORPUS_PATH = Path(__file__).resolve().parent / "fixtures" / "ai_transaction_cases.jsonl"
EXPECTED_CATEGORIES = {
    "money_shorthand",
    "multiple_transactions",
    "relative_date",
    "ambiguous",
    "missing_information",
}


def run_interactive_test() -> None:
    """Read transaction descriptions from the terminal and show OpenAI's parse."""
    print("Kiểm tra hiểu câu nhập với OpenAI. Nhập 'q' để thoát.\n")

    while True:
        try:
            user_input = input("Mô tả giao dịch: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nĐã thoát.")
            return

        if user_input.lower() in {"q", "quit", "exit"}:
            print("Đã thoát.")
            return
        if not user_input:
            print("Bạn chưa nhập câu. Hãy thử lại.\n")
            continue

        try:
            start_time = time.perf_counter()
            result = extract_with_openai_for_test(
                user_input,
                reference_date=date.today(),
            )
            elapsed = time.perf_counter() - start_time

            print(f"\nOpenAI hiểu được (thời gian: {elapsed:.2f}s):")
            if result.transactions:
                print(
                    json.dumps(
                        result.model_dump(mode="json"),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print("Không nhận diện được giao dịch; transactions rỗng.")
            print()
        except Exception as error:
            print(f"\nLỗi khi gọi OpenAI: {type(error).__name__}: {error}\n")


def extract_with_openai_for_test(
    user_input: str,
    reference_date: date,
) -> TransactionList:
    api_key = os.getenv("OPENAI_API_KEY")
    model = os.getenv("OPENAI_MODEL")

    if not api_key or not model:
        raise ValueError(
            "Thiếu OPENAI_API_KEY hoặc OPENAI_MODEL trong AI_PROJECT/.env"
        )

    system_instruction = (
        SYSTEM_INSTRUCTION
        + f"\nNgày tham chiếu hôm nay là {reference_date.isoformat()}.\n"
        + "Tuần bắt đầu vào thứ hai và kết thúc vào chủ nhật. Hãy tính các "
        "ngày tương đối dựa trên ngày tham chiếu này; không dựa vào ngày hệ "
        "thống của máy chủ mô hình. Nếu câu chỉ thể hiện dự định trong tương "
        "lai hoặc không đủ căn cứ để xác định số tiền/hướng thu chi, trả danh "
        "sách transactions rỗng. Nếu số tiền và hướng thu chi rõ nhưng chỉ "
        "chưa rõ danh mục, dùng danh mục Khác phù hợp với type. Trà sữa được "
        "xếp vào danh mục Cà phê."
    )

    client = OpenAI(api_key=api_key)
    response = client.responses.parse(
        model=model,
        instructions=system_instruction,
        input=user_input,
        text_format=TransactionList,
    )

    if response.output_parsed is None:
        raise RuntimeError("OpenAI không trả về dữ liệu giao dịch hợp lệ.")

    return response.output_parsed


def load_cases() -> list[dict]:
    with CORPUS_PATH.open(encoding="utf-8") as corpus_file:
        return [json.loads(line) for line in corpus_file if line.strip()]


def canonical_transactions(transactions: list[dict]) -> Counter:
    """Compare the facts users care about, independent of output ordering."""
    return Counter(
        (
            item["amount"],
            item["category"],
            item["type"],
            item.get("date"),
            item.get("date_is_default", False),
        )
        for item in transactions
    )


def field_match_count(expected: list[dict], actual: list[dict], field: str) -> int:
    """Count matching field values without depending on transaction order."""
    expected_values = Counter(item.get(field) for item in expected)
    actual_values = Counter(item.get(field) for item in actual)
    return sum((expected_values & actual_values).values())


class TestAICorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = load_cases()

    def test_corpus_has_one_hundred_cases(self) -> None:
        self.assertEqual(len(self.cases), 100)

    def test_each_scenario_has_twenty_cases(self) -> None:
        counts = Counter(case["category"] for case in self.cases)
        self.assertEqual(set(counts), EXPECTED_CATEGORIES)
        self.assertEqual(counts, Counter({category: 20 for category in EXPECTED_CATEGORIES}))

    def test_ids_are_unique_and_required_fields_exist(self) -> None:
        ids = [case["case_id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for case in self.cases:
            with self.subTest(case_id=case["case_id"]):
                self.assertTrue(case["input"].strip())
                date.fromisoformat(case["reference_date"])
                self.assertIsInstance(case["expected_transactions"], list)

    def test_expected_transactions_match_extraction_contract(self) -> None:
        allowed_categories = {
            "Ăn uống", "Cà phê", "Đi lại", "Tiền trọ", "Học tập",
            "Giải trí", "Mua sắm", "Sức khỏe", "Khác", "Gia đình gửi",
            "Làm thêm", "Học bổng",
        }
        for case in self.cases:
            for item in case["expected_transactions"]:
                with self.subTest(case_id=case["case_id"], transaction=item):
                    self.assertIsInstance(item["amount"], int)
                    self.assertGreater(item["amount"], 0)
                    self.assertIn(item["category"], allowed_categories)
                    self.assertIn(item["type"], {"income", "expense"})
                    self.assertTrue(item["description"].strip())
                    date.fromisoformat(item["date"])

    def test_missing_information_never_has_expected_transactions(self) -> None:
        cases = [case for case in self.cases if case["category"] == "missing_information"]
        self.assertTrue(cases)
        self.assertTrue(all(case["expected_transactions"] == [] for case in cases))


def run_live_benchmark(limit: int | None = None) -> int:

    cases = load_cases()
    if limit is not None:
        cases = cases[:limit]

    results: dict[str, list[int]] = {
        category: [0, 0] for category in sorted(EXPECTED_CATEGORIES)
    }
    field_totals = Counter()
    field_matches = Counter()
    consecutive_errors = 0
    latencies = []
    for index, case in enumerate(cases, start=1):
        category = case["category"]
        results[category][1] += 1
        print(f"[{index}/{len(cases)}] {case['case_id']}: {case['input']}", flush=True)
        try:
            start_time = time.perf_counter()

            result = extract_with_openai_for_test(
                case["input"],
                reference_date=date.fromisoformat(case["reference_date"]),
            )

            elapsed = time.perf_counter() - start_time
            latencies.append(elapsed)
            print(f"  Thời gian OpenAI: {elapsed:.2f}s")

            actual = [item.model_dump(mode="json") for item in result.transactions]
            expected = case["expected_transactions"]
            passed = canonical_transactions(actual) == canonical_transactions(expected)
            results[category][0] += int(passed)

            if expected:
                expected_count = len(expected)
                for field in ("amount", "category", "type", "date", "date_is_default"):
                    field_totals[field] += expected_count
                    field_matches[field] += field_match_count(expected, actual, field)

            consecutive_errors = 0
            if not passed:
                print("  FAIL expected:", json.dumps(expected, ensure_ascii=False))
                print("       actual:  ", json.dumps(actual, ensure_ascii=False))
            time.sleep(0.25)
        except Exception as error:
            consecutive_errors += 1
            print(f"  ERROR {type(error).__name__}: {error}")
            if consecutive_errors >= 3:
                print("Stopping after three consecutive API errors.")
                break

    print("\nKết quả theo nhóm:")
    total_passed = total_cases = 0
    for category, (passed, attempted) in results.items():
        print(f"- {category}: {passed}/{attempted}")
        total_passed += passed
        total_cases += attempted
    accuracy = 100 * total_passed / total_cases if total_cases else 0
    print(f"Độ chính xác theo câu: {accuracy:.1f}% ({total_passed}/{total_cases})")
    print("Mục tiêu trong kế hoạch: >= 95%")
    if field_totals:
        print("Độ khớp các trường bắt buộc:")
        for field in ("amount", "category", "type", "date", "date_is_default"):
            correct = field_matches[field]
            total = field_totals[field]
            print(f"- {field}: {100 * correct / total:.1f}% ({correct}/{total})")
    if latencies:
        print(
            f"Thời gian trung bình: "
            f"{sum(latencies) / len(latencies):.2f}s/câu "
            f"({len(latencies)} câu thành công)"
        )

    return 0 if total_cases and total_passed == total_cases else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call OpenAI for the corpus (uses API quota and may incur cost).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Run only the first N corpus cases with --live.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run offline corpus integrity checks instead of interactive OpenAI input.",
    )
    arguments = parser.parse_args()
    if arguments.live and arguments.offline:
        parser.error("--live and --offline cannot be used together")
    if arguments.limit is not None and arguments.limit < 1:
        parser.error("--limit must be a positive integer")
    if arguments.limit is not None and not arguments.live:
        parser.error("--limit can only be used with --live")

    if arguments.live:
        raise SystemExit(run_live_benchmark(arguments.limit))
    if arguments.offline:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    else:
        run_interactive_test()
