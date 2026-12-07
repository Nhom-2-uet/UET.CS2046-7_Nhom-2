# AI Expense Assistant

Ứng dụng quản lý tài chính cá nhân có trợ lý AI, xây dựng bằng Streamlit, Python và MySQL.

## Cấu trúc

```text
AI_PROJECT/
├── pyproject.toml
├── requirements.txt
├── .env.example
├── database/                  # SQL schema, dữ liệu mẫu, migrations
├── src/finance_app/
│   ├── api/                   # Router nhận lệnh ứng dụng
│   ├── ai/                    # Tích hợp model và prompts
│   ├── database/              # Kết nối database
│   ├── frontend/              # Giao diện Streamlit
│   ├── models/                # Đối tượng miền
│   ├── repositories/          # Truy vấn dữ liệu
│   ├── schemas/               # Kiểu dữ liệu vào/ra
│   └── services/              # Nghiệp vụ và phân tích
└── DEPLOY.md

tests/
├── ai/                        # Corpus và benchmark AI
├── fixtures/
├── integration/               # Kiểm tra kết nối dịch vụ ngoài
└── unit/                      # Kiểm thử logic backend
```

## Chạy local

1. Tạo `AI_PROJECT/.env` từ `AI_PROJECT/.env.example` và điền cấu hình MySQL, OpenAI.
2. Từ thư mục repository, chạy `Chay_local.bat` trên Windows.

Có thể cài package từ `AI_PROJECT` bằng `python -m pip install -e .`; sau đó chạy giao diện bằng:

```powershell
python -m streamlit run .\src\finance_app\frontend\app.py
```

Hướng dẫn triển khai database và Streamlit Cloud nằm trong [AI_PROJECT/DEPLOY.md](AI_PROJECT/DEPLOY.md). Hướng dẫn corpus AI nằm trong [tests/README.md](tests/README.md).
