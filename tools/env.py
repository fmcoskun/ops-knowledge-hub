import os


def database_url() -> str:
    """Owner connection for command-line tools; exits with a readable message."""
    if url := os.getenv("DATABASE_URL"):
        return url
    raise SystemExit("DATABASE_URL is not set. Copy .env.example to .env first.")
