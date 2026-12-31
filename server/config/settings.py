import os
from pathlib import Path
from typing import Annotated, Literal, Self

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator, model_validator


class EnvironmentSettings(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    @classmethod
    def from_env(cls, env_file: Path | None = Path(".env")) -> Self:
        file_values = (
            dotenv_values(env_file, encoding="utf-8-sig", interpolate=False)
            if env_file is not None and env_file.is_file()
            else {}
        )
        values = {}
        for name, field in cls.model_fields.items():
            key = field.alias or name.upper()
            value = os.environ.get(key, file_values.get(key))
            if value is not None:
                values[field.alias or name] = value
        return cls.model_validate(values)


class DatabaseSettings(EnvironmentSettings):
    host: str = Field(default="localhost", alias="DB_HOST", min_length=1)
    port: int = Field(default=3306, alias="DB_PORT", ge=1, le=65535)
    database: str = Field(
        default="tts_agent", alias="DB_NAME", pattern=r"^[A-Za-z0-9_]{1,64}$"
    )
    connect_timeout: int = Field(default=5, alias="DB_CONNECT_TIMEOUT", gt=0)
    read_timeout: int = Field(default=10, alias="DB_READ_TIMEOUT", gt=0)
    write_timeout: int = Field(default=10, alias="DB_WRITE_TIMEOUT", gt=0)
    user: str = Field(min_length=1)
    password: SecretStr = Field(min_length=1, repr=False)


class ReaderSettings(DatabaseSettings):
    user: str = Field(default="tts_agent_reader", alias="DB_USER", min_length=1)
    password: SecretStr = Field(alias="DB_PASSWORD", min_length=1, repr=False)


class SetupSettings(DatabaseSettings):
    user: str = Field(default="tts_agent_dev", alias="DB_ADMIN_USER", min_length=1)
    password: SecretStr = Field(alias="DB_ADMIN_PASSWORD", min_length=1, repr=False)


class AppSettings(EnvironmentSettings):
    llm_provider: Literal["mock", "ollama", "gemini", "groq"] = "mock"
    llm_model: str | None = None
    llm_timeout_seconds: Annotated[int, Field(gt=0)] = 60
    gemini_api_key: SecretStr | None = Field(default=None, repr=False)
    groq_api_key: SecretStr | None = Field(default=None, repr=False)
    ollama_base_url: HttpUrl = HttpUrl("http://localhost:11434")
    ollama_think: bool | None = None
    max_result_rows: Annotated[int, Field(gt=0)] = 100
    select_timeout_ms: Annotated[int, Field(gt=0)] = 5000
    max_corrections: Annotated[int, Field(ge=0, le=3)] = 3
    max_llm_calls_per_turn: Annotated[int, Field(gt=0)] = 5
    schema_small_max_tables: Annotated[int, Field(gt=0)] = 20
    schema_small_max_columns: Annotated[int, Field(gt=0)] = 200
    schema_catalog_page_bytes: Annotated[int, Field(gt=0)] = 64000
    schema_max_expansions: Annotated[int, Field(gt=0)] = 2
    max_clarification_turns: Annotated[int, Field(ge=0)] = 3
    v2_writes_enabled: bool = False

    @field_validator("llm_model", "gemini_api_key", "groq_api_key", "ollama_think", mode="before")
    @classmethod
    def blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def validate_provider_settings(self) -> Self:
        if self.llm_provider != "mock" and self.llm_model is None:
            raise ValueError("LLM_MODEL is required for a live provider")
        if self.llm_provider == "gemini" and self.gemini_api_key is None:
            raise ValueError("GEMINI_API_KEY is required for Gemini")
        if self.llm_provider == "groq" and self.groq_api_key is None:
            raise ValueError("GROQ_API_KEY is required for Groq")
        if self.v2_writes_enabled:
            raise ValueError("V2_WRITES_ENABLED must be false in the read-only release")
        return self
