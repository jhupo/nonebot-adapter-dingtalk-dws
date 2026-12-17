from pathlib import Path

from tarina.lang import lang

from .model import Lang

lang.load(Path(__file__).parent)
tr = Lang.nba_dingtalk_dws
