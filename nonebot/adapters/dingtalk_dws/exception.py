from nonebot.exception import ActionFailed

from .i18n import tr


class DWSError(ActionFailed):
    def __init__(self, reason: str = "cli") -> None:
        super().__init__("dingtalk_dws", getattr(tr, reason)())
        self.reason = reason
