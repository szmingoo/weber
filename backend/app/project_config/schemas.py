from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

Environment = Literal["default", "local_mock", "cloud_mock", "test", "production"]
DatabaseType = Literal["mysql", "postgresql"]


class SSHConfig(BaseModel):
    enabled: bool = False
    host: str = Field(default="", max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="", max_length=128)
    auth_method: Literal["password", "private_key"] = "password"
    password: SecretStr | None = None
    private_key: SecretStr | None = None
    passphrase: SecretStr | None = None
    fingerprint: str = Field(default="", max_length=128)


class SSLConfig(BaseModel):
    enabled: bool = False
    verify: bool = True
    ca_cert: str = Field(default="", max_length=100000)
    client_cert: str = Field(default="", max_length=100000)
    client_key: SecretStr | None = None


class DatabaseProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")
    host: str = Field(min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str = Field(default="", max_length=128)
    password: SecretStr | None = None
    inherit_secrets_from_default: bool = False
    database: str = Field(default="", max_length=128)
    ssh: SSHConfig = Field(default_factory=SSHConfig)
    ssl: SSLConfig = Field(default_factory=SSLConfig)

    @field_validator("host")
    @classmethod
    def host_only(cls, value: str) -> str:
        value = value.strip()
        if not value or "://" in value or any(char in value for char in "/\\\x00\n\r"):
            raise ValueError("数据库地址应填写 IP 或主机名")
        return value


class DatabaseConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    database_type: DatabaseType = "mysql"
    profiles: dict[Environment, DatabaseProfile] = Field(min_length=1, max_length=5)
    version: int | None = Field(default=None, ge=1)

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请输入连接名称")
        return value.strip()

    @model_validator(mode="after")
    def has_default(self):
        if "default" not in self.profiles:
            raise ValueError("请配置默认设置")
        return self


class DatabaseConnectionTestIn(BaseModel):
    database_type: DatabaseType
    profile: DatabaseProfile
    connection_id: int | None = Field(default=None, ge=1)
    environment: Environment = "default"
