"""Environment settings shared by the provider integrations."""

import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, SecretStr

# Live Adzuna probes on 2026-12-12 returned postings in Chicago (US) and Bangalore (IN).
# The sampled salary bounds had unverified periods, currencies, and prediction flags.
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.1-flash-lite"
    adzuna_app_id: SecretStr | None = None
    adzuna_app_key: SecretStr | None = None
    live_enabled: bool = False
    demo_code: SecretStr | None = None


def load_settings() -> Settings:
    values = {**dotenv_values(ENV_FILE), **os.environ}
    return Settings(
        gemini_api_key=values.get("GEMINI_API_KEY") or None,
        gemini_model=values.get("GEMINI_MODEL") or "gemini-3.1-flash-lite",
        adzuna_app_id=values.get("ADZUNA_APP_ID") or None,
        adzuna_app_key=values.get("ADZUNA_APP_KEY") or None,
        live_enabled=(values.get("LIVE_ENABLED") or "").strip().lower() == "true",
        demo_code=values.get("DEMO_CODE") or None,
    )
