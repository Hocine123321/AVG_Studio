"""Windows DPAPI via `ctypes` - exists only to read keys an old install stored.

Before the Electron build, the Windows app encrypted provider API keys with
DPAPI (`CryptProtectData`); every platform now uses one scheme (Fernet, with
its key in the OS keyring - see `avg.config.secrets`). A user upgrading
carries their `secrets.dat` along, so those DPAPI blobs must still be
readable once, and then be rewritten (`secrets.migrate_dpapi_entries`).

Nothing here is used on Linux/macOS: `is_blob` is a pure byte check and
`unprotect` returns `None` there (a DPAPI blob cannot be opened off Windows
anyway). `protect` exists for the test suite, to make a real blob.

Everything returns `None` on failure and never raises, and never logs bytes:
the input is hostile-or-garbled by nature (a copied file, another user's
blob) and the output is a live credential.
"""

from __future__ import annotations

import sys

# Every DPAPI blob starts with dwVersion=1 then the DPAPI provider GUID
# {D08C9DDF-0115-11D1-8C7A-00C04FC297EB}, little-endian. A Fernet token starts
# with "gAAAAA" (base64 of 0x80), so the two can never be confused.
_MAGIC = bytes.fromhex("01000000d08c9ddf")
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def is_blob(data: bytes) -> bool:
    """Whether `data` looks like a DPAPI-protected blob (platform independent)."""
    return data.startswith(_MAGIC)


def _call(fn_name: str, data: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        fn = getattr(crypt32, fn_name)
        pblob = ctypes.POINTER(DataBlob)
        if fn_name == "CryptProtectData":
            fn.argtypes = [pblob, wintypes.LPCWSTR, pblob, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, pblob]
        else:
            fn.argtypes = [pblob, ctypes.POINTER(wintypes.LPWSTR), pblob, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, pblob]
        fn.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL

        buf = ctypes.create_string_buffer(data, len(data)) if data else ctypes.create_string_buffer(0)
        in_blob = DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = DataBlob()
        args = [ctypes.byref(in_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)]
        if not fn(*args):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:  # noqa: BLE001 - this talks to Win32 via ctypes; any failure must read as "could not"
        return None


def unprotect(ciphertext: bytes) -> bytes | None:
    """DPAPI-decrypt for the current Windows user, or `None` on any failure."""
    return _call("CryptUnprotectData", ciphertext)


def protect(plaintext: bytes) -> bytes | None:
    """DPAPI-encrypt for the current Windows user (tests only), or `None`."""
    return _call("CryptProtectData", plaintext)
