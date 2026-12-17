import json
import os
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    SecretStr,
    field_validator,
    model_validator,
)

from .i18n import tr


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, str_min_length=1)
    group_id: str
    robot_id: str | None = None
    receive: Literal["all", "at"]
    mention_id: str | None = None
    token_env: str
    secret_env: str | None = None

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if self.receive == "at" and not (self.mention_id or self.robot_id):
            raise ValueError(tr.config())
        return self

    def credentials(self) -> tuple[SecretStr, SecretStr | None]:
        token = os.getenv(self.token_env, "").strip()
        secret = os.getenv(self.secret_env, "").strip() if self.secret_env else None
        if not token or secret == "":
            raise ValueError(tr.config())
        return SecretStr(token), SecretStr(secret) if secret else None


class Config(BaseModel):
    dingtalk_dws_groups: list[Group] = Field(min_length=1)
    dingtalk_dws_poll_interval: PositiveFloat = Field(5, allow_inf_nan=False)
    dingtalk_dws_cli_path: str = Field("dws", min_length=1)

    @field_validator("dingtalk_dws_groups", mode="before")
    @classmethod
    def parse_groups(cls, value: object) -> object:
        return json.loads(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def unique_routes(self) -> Self:
        groups = self.dingtalk_dws_groups
        robots = [g.robot_id for g in groups if g.robot_id]
        if len(set(robots)) != len(robots):
            raise ValueError(tr.config())
        for keys in (
            {g.group_id for g in groups},
            {g.credentials()[0] for g in groups},
        ):
            if len(keys) != len(groups):
                raise ValueError(tr.config())
        return self
