class Rejected(ValueError):
    """The submitted exercise data violates a public contract."""


class Conflict(Rejected):
    """The requested write cannot follow the current timeline."""


class Missing(Rejected):
    """The requested exercise or published object does not exist."""


def require(condition, message):
    if not condition:
        raise Rejected(message)


def object_value(value):
    require(isinstance(value, dict), "输入必须是 JSON 对象")
    return value


def sequence(value, limit, label):
    require(isinstance(value, list) and 0 < len(value) <= limit, f"{label}须包含 1 至 {limit} 项")
    return value


def integer(value, maximum, label):
    require(type(value) is int and 0 <= value <= maximum, f"{label}需要 0 至 {maximum} 的整数")
    return value
