from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Tuple, Type
from fastapi import Depends
from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

# 1. 定义嵌套子配置结构（自动类型校验与补全）
class AppConfig(BaseModel):
    name: str = "FastAPI-App"
    debug: bool = False
    jwt: str = "change-this-to-a-random-long-secret-key"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120

class DatabaseConfig(BaseModel):
    url: str
    pool_size: int = 10

class RedisConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 6379
    db: int = 0
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    max_connections: int = Field(default=20, gt=0)
    socket_connect_timeout: float = Field(default=5, gt=0)
    health_check_interval: int = Field(default=30, ge=0)

class LLMConfig(BaseModel):
    api_key: str
    model: str = "gpt-4o"
    temperature: float = 0.0


class RabbitMQConfig(BaseModel):
    url: str = Field(default="amqp://127.0.0.1:5672/", repr=False)

# 2. 定义根配置类
class Settings(BaseSettings):
    app: AppConfig = AppConfig()
    database: DatabaseConfig
    redis: RedisConfig = RedisConfig()
    rabbitmq: RabbitMQConfig = RabbitMQConfig()
    llm: LLMConfig

    # 配置加载规则：指定 YAML 文件路径，允许环境变量覆盖（如 DATABASE__URL）
    model_config = SettingsConfigDict(
        yaml_file=Path(__file__).resolve().parents[1] / "config.yaml",
        yaml_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",  # 忽略 YAML 中多余未定义的字段
    )

    # 设置配置读取优先级：环境变量 > config.yaml > 类默认值
    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> Tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(settings_cls),
        )

# 3. 使用 @lru_cache 保证全局单例加载，只读一次磁盘
@lru_cache
def get_settings() -> Settings:
    return Settings()


_MISSING = object()


def get_value(path: str, default: Any = _MISSING) -> Any:
    """按点分隔的路径读取配置，例如 get_value("database.pool_size")。"""
    parts = path.split(".")
    if not path or any(not part or part.startswith("_") for part in parts):
        raise ValueError("配置路径必须是点分隔的字段名，例如 database.pool_size")

    current: Any = get_settings()
    for part in parts:
        if not isinstance(current, BaseModel) or part not in type(current).model_fields:
            if default is not _MISSING:
                return default
            raise KeyError(f"配置项不存在: {path}")
        current = getattr(current, part)
    return current


def Value(path: str, default: Any = _MISSING) -> Any:
    """创建 FastAPI 字段依赖，例如 port: int = Value("redis.port")。"""
    def resolve() -> Any:
        return get_value(path, default)

    return Depends(resolve)


# 4. 导出全局对象与 FastAPI 依赖别名
settings = get_settings()
SettingsDep = Annotated[Settings, Depends(get_settings)]
