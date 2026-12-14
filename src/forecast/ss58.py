"""SS58 addresses to and from 32-byte public keys, in pure Python.

The payload binding tag hashes the hotkey's public key, and the simulator mints fake
hotkeys, so both directions are needed without paying the seconds it takes to import
bittensor. Only the single-byte prefix form (0 to 63, Bittensor uses 42) is handled.
"""

from __future__ import annotations

import hashlib

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {char: i for i, char in enumerate(ALPHABET)}
_CHECKSUM_PREFIX = b"SS58PRE"
DEFAULT_PREFIX = 42


class SS58Error(ValueError):
    pass


def _b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = ALPHABET[rem] + out
    leading = len(data) - len(data.lstrip(b"\0"))
    return "1" * leading + out


def _b58decode(text: str) -> bytes:
    number = 0
    for char in text:
        if char not in _INDEX:
            raise SS58Error(f"{char!r} is not a base58 character")
        number = number * 58 + _INDEX[char]
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading = len(text) - len(text.lstrip("1"))
    return b"\0" * leading + body


def _checksum(data: bytes) -> bytes:
    return hashlib.blake2b(_CHECKSUM_PREFIX + data, digest_size=64).digest()[:2]


def encode(public_key: bytes, prefix: int = DEFAULT_PREFIX) -> str:
    if len(public_key) != 32:
        raise SS58Error(f"a public key is 32 bytes, got {len(public_key)}")
    if not 0 <= prefix < 64:
        raise SS58Error(f"prefix {prefix} needs the two-byte form, which is not supported")
    body = bytes([prefix]) + public_key
    return _b58encode(body + _checksum(body))


def decode(address: str) -> bytes:
    """The 32-byte public key behind an address, after checking its checksum."""
    raw = _b58decode(address)
    if len(raw) != 35:
        raise SS58Error(f"{address!r} does not decode to a single-prefix 32-byte key")
    body, checksum = raw[:33], raw[33:]
    if body[0] >= 64:
        raise SS58Error(f"{address!r} uses a two-byte prefix")
    if _checksum(body) != checksum:
        raise SS58Error(f"{address!r} has a bad checksum")
    return body[1:]
