import os
import secrets

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///onboarding.db")
TOKEN_SECRET = os.getenv("TOKEN_SECRET") or secrets.token_urlsafe(32)
S3_BUCKET = os.getenv("S3_BUCKET", "onboarding-files")
