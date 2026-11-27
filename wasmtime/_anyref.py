import ctypes
from typing import TYPE_CHECKING, Optional

from . import _ffi as ffi
from ._managed import Managed

if TYPE_CHECKING:
    from ._store import Storelike


class AnyRef(Managed[ffi.wasmtime_anyref_t]):
    """
    An opaque, rooted reference to a WebAssembly GC value.

    Structs, arrays, and i31 references returned by Wasm use this wrapper.
    Pass it back to Wasm functions to inspect or manipulate the value. The
    reference remains alive across Wasm garbage collections until this wrapper
    is closed or collected by Python. Null references are represented by None.

    Non-null references may only be used with the store they came from.
    """

    def __init__(self) -> None:
        raise TypeError("GC references must be obtained from Wasm or from_i31")

    def _delete(self, ref: ffi.wasmtime_anyref_t) -> None:
        ffi.wasmtime_anyref_unroot(ctypes.byref(ref))

    @classmethod
    def _from_raw(cls, raw: ffi.wasmtime_anyref_t) -> "AnyRef":
        ref = cls.__new__(cls)
        owned = ffi.wasmtime_anyref_t()
        # Clone even borrowed callback arguments: they may outlive the callback.
        ffi.wasmtime_anyref_clone(ctypes.byref(raw), ctypes.byref(owned))
        ref._set_ptr(owned)
        return ref

    @classmethod
    def from_i31(cls, store: "Storelike", value: int) -> "AnyRef":
        """Create an i31 reference, wrapping the integer to 31 bits."""
        if not isinstance(value, int):
            raise TypeError("expected an integer")
        raw = ffi.wasmtime_anyref_t()
        ffi.wasmtime_anyref_from_i31(store._context(), value, ctypes.byref(raw))
        ref = cls.__new__(cls)
        ref._set_ptr(raw)
        return ref

    def _check_store(self, store: "Storelike") -> None:
        ref = self.ptr()
        # A context address can be reused after a store is deleted. Compare
        # native store IDs instead, using a temporary immediate reference to
        # obtain the destination ID without retaining a Caller or raw context.
        probe = ffi.wasmtime_anyref_t()
        ffi.wasmtime_anyref_from_i31(store._context(), 0, ctypes.byref(probe))
        try:
            if ref.store_id != probe.store_id:
                raise ValueError("GC reference belongs to a different store")
        finally:
            ffi.wasmtime_anyref_unroot(ctypes.byref(probe))

    def as_i31(self, store: "Storelike", signed: bool = True) -> Optional[int]:
        """Read an i31, or return None if this reference is not an i31."""
        self._check_store(store)
        if signed:
            signed_result = ctypes.c_int32()
            if ffi.wasmtime_anyref_i31_get_s(
                store._context(), ctypes.byref(self.ptr()), ctypes.byref(signed_result)
            ):
                return signed_result.value
        else:
            unsigned_result = ctypes.c_uint32()
            if ffi.wasmtime_anyref_i31_get_u(
                store._context(), ctypes.byref(self.ptr()), ctypes.byref(unsigned_result)
            ):
                return unsigned_result.value
        return None
