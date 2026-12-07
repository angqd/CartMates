import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    data_dir: Path
    log_level: str
    free_delivery_min: int
    price_tolerance: float
    swiggy_mcp_url: str
    # Optional in M0; later milestones will require them.
    telegram_bot_token: str | None
    telegram_group_id: int | None  # negative for groups
    openai_api_key: str | None
    agent_model: str | None
    agent_reasoning_effort: str | None
    swiggy_address_id: str | None
    upi_app: str = "gpay://upi/"
    checkout_timeout_s: float = 45.0
    otel_endpoint: str | None = None   # OTLP/HTTP base URL, e.g. http://phoenix:6006; unset = tracing off
    trace_content: bool = True         # record prompts, tool args and results in spans
    trace_max_chars: int = 8000
    master_key: str | None = None      # Fernet key that encrypts per-household secrets
    lane_idle_s: float = 1800.0        # a household's lane stops after this long with nothing to do
    alert_chat_id: int | None = None   # the owner's Telegram chat: gets user reports (F1); unset = no ping
    # /api_stats cost estimates (DESIGN 15.2): USD per 1M tokens. Unset = tokens only, no ₹ figures.
    llm_price_in: float | None = None
    llm_price_cached_in: float | None = None  # unset = cached input priced as input
    llm_price_out: float | None = None
    usd_inr: float = 88.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "cartmates.db"

    @property
    def tokens_dir(self) -> Path:
        return self.data_dir / "tokens"

    @property
    def registry_path(self) -> Path:
        return self.data_dir / "registry.db"

    @property
    def households_dir(self) -> Path:
        return self.data_dir / "households"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def household_db(self, household_id: int) -> Path:
        return self.households_dir / f"{household_id}.db"


def _optional(name: str) -> str | None:
    # An empty value (as in .env.example) counts as unset.
    return os.environ.get(name) or None


def _optional_int(name: str) -> int | None:
    value = _optional(name)
    return int(value) if value is not None else None


def _optional_float(name: str) -> float | None:
    value = _optional(name)
    return float(value) if value is not None else None


def load_config() -> Config:
    # Real environment variables win over .env (load_dotenv does not override).
    load_dotenv()
    return Config(
        data_dir=Path(os.environ.get("DATA_DIR") or "./data"),
        log_level=os.environ.get("LOG_LEVEL") or "INFO",
        free_delivery_min=int(os.environ.get("FREE_DELIVERY_MIN") or 199),
        price_tolerance=float(os.environ.get("PRICE_TOLERANCE") or 0.05),
        swiggy_mcp_url=os.environ.get("SWIGGY_MCP_URL") or "https://mcp.swiggy.com/im",
        telegram_bot_token=_optional("TELEGRAM_BOT_TOKEN"),
        telegram_group_id=_optional_int("TELEGRAM_GROUP_ID"),
        openai_api_key=_optional("OPENAI_API_KEY"),
        agent_model=_optional("AGENT_MODEL"),
        agent_reasoning_effort=_optional("AGENT_REASONING_EFFORT"),
        swiggy_address_id=_optional("SWIGGY_ADDRESS_ID"),
        upi_app=os.environ.get("UPI_APP") or "gpay://upi/",
        checkout_timeout_s=float(os.environ.get("CHECKOUT_TIMEOUT_S") or 45),
        otel_endpoint=_optional("OTEL_EXPORTER_OTLP_ENDPOINT"),
        trace_content=(os.environ.get("CARTMATES_TRACE_CONTENT") or "1").strip().lower() not in ("0", "false", "no", "off"),
        trace_max_chars=int(os.environ.get("CARTMATES_TRACE_MAX_CHARS") or 8000),
        master_key=_optional("CARTMATES_MASTER_KEY"),
        lane_idle_s=float(os.environ.get("LANE_IDLE_S") or 1800),
        alert_chat_id=_optional_int("ALERT_CHAT_ID"),
        llm_price_in=_optional_float("LLM_PRICE_IN"),
        llm_price_cached_in=_optional_float("LLM_PRICE_CACHED_IN"),
        llm_price_out=_optional_float("LLM_PRICE_OUT"),
        usd_inr=float(os.environ.get("USD_INR") or 88),
    )
