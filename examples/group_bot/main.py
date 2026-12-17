import nonebot
from nonebot.adapters.dingtalk_dws import Adapter


def main() -> None:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)
    nonebot.load_plugins("plugins")
    nonebot.run()


if __name__ == "__main__":
    main()
