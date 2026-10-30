"""仅备份当前 DOCSPACE_DB_URL 指定的 MySQL 库；不依赖 mysqldump。"""

import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy.engine import make_url

from docspace.config import settings


def backup_database(output: Path, db_url=None) -> Path:
    import pymysql

    url = make_url(db_url or settings.db_url)
    if url.get_backend_name() != "mysql" or not url.database:
        raise RuntimeError("本脚本只支持明确指定库名的 MySQL")
    connection = pymysql.connect(
        host=url.host,
        port=url.port or 3306,
        user=url.username,
        password=url.password,
        database=url.database,
        charset="utf8mb4",
        binary_prefix=True,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as stream, connection.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            cursor.execute("SHOW TABLES")
            tables = [r[0] for r in cursor.fetchall()]
            stream.write(
                "-- 当前应用数据库的一致性快照；包含敏感凭据，禁止提交版本库\nSET NAMES utf8mb4;\nSET FOREIGN_KEY_CHECKS=0;\n"
            )
            for name in tables:
                quoted = "`" + name.replace("`", "``") + "`"
                cursor.execute("SHOW CREATE TABLE " + quoted)
                stream.write(f"DROP TABLE IF EXISTS {quoted};\n" + cursor.fetchone()[1] + ";\n")
                cursor.execute("SELECT * FROM " + quoted)
                columns = ",".join("`" + d[0].replace("`", "``") + "`" for d in cursor.description)
                placeholders = ",".join(["%s"] * len(cursor.description))
                for row in cursor:
                    stream.write(
                        cursor.mogrify(
                            f"INSERT INTO {quoted} ({columns}) VALUES ({placeholders});", row
                        )
                        + "\n"
                    )
            stream.write("SET FOREIGN_KEY_CHECKS=1;\n")
            connection.rollback()
        return output
    finally:
        connection.close()


if __name__ == "__main__":
    path = Path("backups") / ("database-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".sql")
    backup_database(path)
    print(f"数据库备份已保存：{path}")
