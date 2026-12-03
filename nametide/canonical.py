import hashlib
import json

MAX_DOCUMENT_BYTES = 8 * 1024 * 1024


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()
