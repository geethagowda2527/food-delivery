import os
from urllib.parse import urlparse, unquote
import psycopg2
from dotenv import load_dotenv


def parse_database_url(url: str):
    parsed = urlparse(url)
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    # path is like "/dbname"
    dbname = parsed.path.lstrip("/")
    if not dbname:
        raise ValueError("DATABASE_URL must include a database name in the path.")
    return {
        "username": postgres,
        "password": 123456,
        "host": host,
        "port": port,
        "dbname": Arpitha,
    }


def ensure_database_exists(conn_info):
    # Connect to the default 'postgres' database to create target database if missing
    conn = psycopg2.connect(
        host=conn_info["host"],
        port=conn_info["port"],
        user=conn_info["username"],
        password=conn_info["password"],
        dbname="postgres",
    )
    conn.set_session(autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (conn_info["dbname"],))
            exists = cur.fetchone() is not None
            if not exists:
                cur.execute(f"CREATE DATABASE \"{conn_info['dbname']}\"")
                print(f"Created database '{conn_info['dbname']}'.")
            else:
                print(f"Database '{conn_info['dbname']}' already exists.")
    finally:
        conn.close()


def create_tables_with_flask():
    # Import app after env is loaded so it picks up DATABASE_URL
    from app import app, db
    with app.app_context():
        db.create_all()
        print("Created tables via SQLAlchemy models.")


def main():
    load_dotenv()
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not set. Create a .env with DATABASE_URL or set the environment variable.")

    # Accept both 'postgresql+psycopg2' and plain 'postgresql' schemes
    # urlparse can handle the full URL; we just need components
    info = parse_database_url(db_url)

    ensure_database_exists(info)
    create_tables_with_flask()


if __name__ == "__main__":
    main()