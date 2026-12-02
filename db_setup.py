import os
import re
import psycopg2
from urllib.parse import urlparse
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Parse database connection parameters from environment variables
def _params_from_dsn(dsn: str):
    """Parse a postgres:// URL or key=value DSN with libpq's own parser."""
    from psycopg2.extensions import parse_dsn

    parsed = parse_dsn(dsn)
    params = {
        'host': parsed.get('host', 'localhost'),
        'port': int(parsed.get('port', 5432)),
        'database': parsed.get('dbname', 'postgres'),
        'user': parsed.get('user', 'postgres'),
        'password': parsed.get('password', ''),
    }
    # Keep extra libpq options such as sslmode / connect_timeout.
    for key, value in parsed.items():
        if key not in ('host', 'port', 'dbname', 'user', 'password'):
            params[key] = value
    return params


def get_db_params():
    """Database connection parameters, in order of precedence:

    1. DATABASE_URL  — postgresql://user:pass@host:port/db (preferred)
    2. SUPABASE_URL  — legacy: a postgresql:// URL, or host[:port] / http(s)://host:port
    3. SUPABASE_HOST / SUPABASE_PORT (+ SUPABASE_DB, DB_USER/SUPABASE_KEY, SUPABASE_PASSWORD)
    """
    for var in ('DATABASE_URL', 'SUPABASE_URL'):
        value = (os.getenv(var) or '').strip()
        if value.startswith(('postgresql://', 'postgres://')):
            return _params_from_dsn(value)

    user = os.getenv('DB_USER') or os.getenv('SUPABASE_KEY', 'postgres')
    database = os.getenv('SUPABASE_DB', 'postgres')
    password = os.getenv('SUPABASE_PASSWORD', 'postgres')

    supabase_url = (os.getenv('SUPABASE_URL') or '').strip()
    if supabase_url:
        if supabase_url.startswith(('http://', 'https://')):
            parsed_url = urlparse(supabase_url)
            host = parsed_url.hostname
            port = parsed_url.port or 5432
        else:
            host, _, port_s = supabase_url.partition(':')
            port = int(port_s) if port_s else 5432
        return {'host': host, 'port': port, 'database': database, 'user': user, 'password': password}

    return {
        'host': os.getenv('SUPABASE_HOST', 'localhost'),
        'port': int(os.getenv('SUPABASE_PORT', '5432')),
        'database': database,
        'user': user,
        'password': password,
    }

# Get database connection parameters
db_params = get_db_params()

def setup_database():
    """Create or upgrade the schema by applying pending migrations (see migrations/)."""
    from db_migrate import run_migrations

    applied = run_migrations(db_params)
    if applied:
        print(f"Database migrated: {', '.join(applied)}")
    else:
        print("Database schema is up to date.")


if __name__ == "__main__":
    setup_database()
