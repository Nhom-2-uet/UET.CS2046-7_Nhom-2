"""Manual MySQL connectivity check; requires configured database credentials."""

from pathlib import Path
import sys

SRC_DIR = Path(__file__).resolve().parents[2] / "AI_PROJECT" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from finance_app.database.connection import get_connection


connection = None

try:
    connection = get_connection()
    print("Kết nối MySQL thành công!")
    print("Database đang kết nối:", connection.database)
except Exception as error:
    print("Kết nối thất bại:")
    print(error)
finally:
    if connection is not None and connection.is_connected():
        connection.close()
        print("Đã đóng kết nối.")
