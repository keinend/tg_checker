"""Protect locally stored dialog text with Windows DPAPI for the current user."""

import ctypes
from ctypes import wintypes
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
import os


CRYPTPROTECT_UI_FORBIDDEN = 0x01
DIGEST_SIZE = sha256().digest_size


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


@lru_cache(maxsize=1)
def _functions():
    if os.name != "nt":
        raise OSError("Dialog encryption requires Windows DPAPI.")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob_pointer = ctypes.POINTER(_DataBlob)
    remaining_args = (
        blob_pointer,  # Optional entropy
        ctypes.c_void_p,  # Reserved
        ctypes.c_void_p,  # Optional prompt
        wintypes.DWORD,
        blob_pointer,  # Output
    )

    protect = crypt32.CryptProtectData
    protect.argtypes = (blob_pointer, wintypes.LPCWSTR, *remaining_args)
    protect.restype = wintypes.BOOL

    unprotect = crypt32.CryptUnprotectData
    unprotect.argtypes = (blob_pointer, ctypes.POINTER(wintypes.LPWSTR), *remaining_args)
    unprotect.restype = wintypes.BOOL

    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p
    return protect, unprotect, local_free


def _transform(payload: bytes, *, decrypt: bool) -> bytes:
    protect, unprotect, local_free = _functions()
    operation = unprotect if decrypt else protect
    buffer = ctypes.create_string_buffer(payload)
    source = _DataBlob(len(payload), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = _DataBlob()
    try:
        if not operation(
            ctypes.byref(source), None, None, None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            if output.pbData:
                if decrypt:
                    ctypes.memset(output.pbData, 0, output.cbData)
                local_free(ctypes.cast(output.pbData, ctypes.c_void_p))
    finally:
        ctypes.memset(buffer, 0, len(buffer))


def encrypt_text(text: str) -> bytes:
    """Return current-user protected bytes suitable for a SQLite BLOB."""
    payload = text.encode("utf-8")
    return _transform(sha256(payload).digest() + payload, decrypt=False)


def decrypt_text(data: bytes) -> str:
    """Decode protected bytes and reject an invalid payload."""
    protected = _transform(data, decrypt=True)
    digest, payload = protected[:DIGEST_SIZE], protected[DIGEST_SIZE:]
    # Verify the decoded payload even when Windows reports successful unprotection.
    if not compare_digest(digest, sha256(payload).digest()):
        raise ValueError("Invalid protected dialog data.")
    try:
        return payload.decode("utf-8")
    except UnicodeError:
        raise ValueError("Invalid protected dialog text.") from None
