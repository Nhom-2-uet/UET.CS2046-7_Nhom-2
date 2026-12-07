"""AI transaction extractor use cases."""

import json
import re
from datetime import date
from openai import OpenAI

from finance_app.config import get_setting
from finance_app.schemas.transaction_schema import TransactionList
from finance_app.ai.prompts.transaction_prompt import SYSTEM_INSTRUCTION


_UNIT_PRICE_PATTERN = re.compile(
    r"(?P<qty>\d+)\s*(?:cái|chiếc|ổ|hộp|phần)\s+(?P<item>[^,;.!?]+?)"
    r"[,;]?\s*mỗi\s+(?:cái|chiếc|ổ|hộp|phần)\s+(?:giá\s*)?"
    r"(?P<price>\d+(?:[.,]\d+)?)\s*(?P<unit>k|nghìn|ngàn|tr|triệu|đ|đồng)\b",
    re.IGNORECASE,
)


def _correct_quantity_price(input_text: str, result: TransactionList) -> None:
    """Enforce explicit quantity × unit price and preserve the named item."""
    match = _UNIT_PRICE_PATTERN.search(input_text)
    if not match or not result.transactions:
        return

    raw_price = match.group("price").replace(",", ".")
    multiplier = {
        "k": 1_000, "nghìn": 1_000, "ngàn": 1_000,
        "tr": 1_000_000, "triệu": 1_000_000,
    }.get(match.group("unit").casefold(), 1)
    amount = int(float(raw_price) * multiplier) * int(match.group("qty"))
    item = " ".join(match.group("item").split()).strip()
    transaction = result.transactions[0]
    transaction.amount = amount
    transaction.category = "Ăn uống"
    transaction.type = "expense"
    transaction.description = f"Mua {match.group('qty')} {item}"


def extract_with_openai(
    user_input: str,
    reference_date: date | None = None,
) -> TransactionList:
    """Extract transactions and validate them, optionally anchoring relative dates."""
    api_key = get_setting("OPENAI_API_KEY")
    model = get_setting("OPENAI_MODEL")

    if not api_key or not model:
        raise ValueError("Thiếu OPENAI_API_KEY hoặc OPENAI_MODEL trong cấu hình môi trường")
    if not user_input or not user_input.strip():
        raise ValueError("Nội dung nhập không được để trống")

    today = reference_date or date.today()
    system_instruction = (
        SYSTEM_INSTRUCTION
        + f"\nNgày tham chiếu hôm nay là {today.isoformat()}.\n"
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

    result = response.output_parsed
    _correct_quantity_price(user_input, result)
    return result
