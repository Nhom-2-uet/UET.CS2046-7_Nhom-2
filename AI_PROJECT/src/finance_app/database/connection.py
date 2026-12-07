"""Tạo kết nối Python tới MySQL Server."""

from pathlib import Path

import mysql.connector
from dotenv import load_dotenv
from mysql.connector import Error

from finance_app.config import get_setting


# Keep local .env loading anchored at AI_PROJECT, independent of the caller's cwd.
PROJECT_DIR = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_DIR / ".env")


def get_connection():
    """Mở và trả về một kết nối tới database của ứng dụng."""

    required_settings = ("DB_USER", "DB_PASSWORD")
    missing_settings = [name for name in required_settings if not get_setting(name)]

    if missing_settings:
        names = ", ".join(missing_settings)
        raise RuntimeError(
            f"Thiếu cấu hình {names}. Hãy tạo AI_PROJECT/.env "
            "dựa trên AI_PROJECT/.env.example."
        )

    try:
        connection_options = {
            "host": get_setting("DB_HOST", "127.0.0.1"),
            "port": int(get_setting("DB_PORT", "3306")),
            "user": get_setting("DB_USER"),
            "password": get_setting("DB_PASSWORD"),
            "database": get_setting("DB_NAME", "chi_tieu_sinh_vien"),
            "connection_timeout": 5,
        }
        ssl_ca = get_setting("DB_SSL_CA")
        if ssl_ca:
            connection_options.update(
                ssl_ca=ssl_ca,
                ssl_verify_cert=True,
                ssl_verify_identity=True,
            )
        return mysql.connector.connect(**connection_options)
    except Error as exc:
        raise RuntimeError(
            "Không kết nối được MySQL. Hãy kiểm tra MySQL Server đang chạy, "
            "địa chỉ host/port, tài khoản và tên database trong AI_PROJECT/.env. "
            f"Chi tiết lỗi: {exc}"
        ) from exc
