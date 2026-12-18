from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    Json,
    PositiveFloat,
    SecretStr,
    field_validator,
    model_validator,
)

from .i18n import tr


class Group(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, str_strip_whitespace=True, str_min_length=1
    )
    group_id: str
    robot_id: str | None = None
    receive: Literal["all", "at"]
    mention_id: str | None = None
    token: SecretStr
    secret: SecretStr | None = None

    @field_validator("token", "secret")
    @classmethod
    def validate_credential(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw or "${" in raw:
            raise ValueError(tr.config())
        return SecretStr(raw)

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if self.receive == "at" and not (self.mention_id or self.robot_id):
            raise ValueError(tr.config())
        return self


class Config(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    dingtalk_dws_groups: list[Group] | Json[list[Group]] = Field(min_length=1)
    dingtalk_dws_poll_interval: PositiveFloat = Field(5, allow_inf_nan=False)
    dingtalk_dws_cli_path: str = Field("dws", min_length=1)

    @model_validator(mode="after")
    def unique_routes(self) -> Self:
        groups = self.dingtalk_dws_groups
        robots = [g.robot_id for g in groups if g.robot_id]
        if len(set(robots)) != len(robots):
            raise ValueError(tr.config())
        for keys in (
            {g.group_id for g in groups},
            {g.token for g in groups},
        ):
            if len(keys) != len(groups):
                raise ValueError(tr.config())
        return self
