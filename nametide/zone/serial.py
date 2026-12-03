from nametide.errors import integer

MODULUS = 1 << 32
HALF = MODULUS // 2


def read_serial(value):
    return integer(value, MODULUS - 1, "SOA 序列")


def relation(before, after):
    gap = (after - before) % MODULUS
    if gap == 0:
        return "equal"
    if gap == HALF:
        return "ambiguous"
    return "forward" if gap < HALF else "backward"
