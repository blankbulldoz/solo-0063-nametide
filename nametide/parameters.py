import re

from .errors import integer, require

TOKEN = re.compile(r"[a-z][a-z0-9-]{0,31}\Z", re.ASCII)
MAX_SECOND = 2**31 - 1


def token(value, label):
    require(isinstance(value, str) and TOKEN.fullmatch(value), f"{label}须使用小写字母、数字或连字符")
    return value


def second(value):
    return integer(value, MAX_SECOND, "演练秒")
