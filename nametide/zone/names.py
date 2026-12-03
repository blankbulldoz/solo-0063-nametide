import re

from nametide.errors import require

LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\Z", re.ASCII)


def domain(value, *, wildcard=False):
    require(isinstance(value, str), "域名必须是字符串")
    raw = value.rstrip(".") if not value.endswith("..") else value
    labels = raw.lower().split(".")
    require(len(raw) <= 253 and all(
        LABEL.fullmatch(label) or (wildcard and index == 0 and label == "*")
        for index, label in enumerate(labels)
    ), "域名含无效标签，须使用 ASCII 绝对域名")
    return ".".join(labels) + "."


def inside(name, apex):
    return name == apex or name.endswith("." + apex)


def ancestors(name, apex):
    while inside(name, apex):
        yield name
        if name == apex:
            break
        name = name.split(".", 1)[1]
