import gc
import unittest
import weakref
from unittest.mock import patch

from wasmtime import (
    AnyRef, Config, Engine, Func, FuncType, Global, GlobalType, Instance,
    Module, Store, Table, TableType, Limits, Val, ValType, WasmtimeError,
)


MODULE = """
(module
  (type $box (struct (field i64)))
  (type $other (struct (field i32)))
  (type $array (array i64))
  (type $args (struct (field (ref eq))))
  (type $constructor (struct (field i32) (field (ref eq))))
  (global (export "result") (mut eqref) (ref.null eq))
  (func (export "box") (param i64) (result (ref $box))
    local.get 0
    struct.new $box)
  (func (export "other") (result (ref $other))
    i32.const 1
    struct.new $other)
  (func (export "array") (result (ref $array))
    i64.const 42
    i32.const 3
    array.new $array)
  (func (export "array_len") (param (ref eq)) (result i32)
    local.get 0
    ref.cast (ref $array)
    array.len)
  (func (export "get_int63") (param (ref eq)) (result i64)
    local.get 0
    ref.cast (ref $box)
    struct.get $box 0)
  (func (export "typed_get") (param (ref $box)) (result i64)
    local.get 0
    struct.get $box 0)
  (func (export "identity") (param anyref) (result anyref)
    local.get 0)
  (func (export "i31") (param i32) (result (ref i31))
    local.get 0
    ref.i31)
  (func (export "read_i31") (param (ref i31)) (result i32)
    local.get 0
    i31.get_u)
  (func (export "constructor") (param (ref eq)) (result (ref eq))
    i32.const 7
    local.get 0
    struct.new $args
    struct.new $constructor)
  (func (export "get_constructor_tag") (param (ref eq)) (result i32)
    local.get 0
    ref.cast (ref $constructor)
    struct.get $constructor 0)
  (func (export "get_constructor_field") (param (ref eq) i32) (result (ref eq))
    local.get 1
    if
      unreachable
    end
    local.get 0
    ref.cast (ref $constructor)
    struct.get $constructor 1
    ref.cast (ref $args)
    struct.get $args 0)
)
"""


class TestGC(unittest.TestCase):
    def setUp(self):
        config = Config()
        config.wasm_gc = True
        self.engine = Engine(config)
        self.store = Store(self.engine)
        self.instance = Instance(self.store, Module(self.engine, MODULE), [])
        self.exports = {
            name: item for name, item in self.instance.exports(self.store).items()
            if isinstance(item, Func)
        }
        result = self.instance.exports(self.store)["result"]
        assert isinstance(result, Global)
        self.result = result

    def test_struct_roundtrip_and_python_integer(self):
        value = (1 << 63) - 1
        ref = self.exports["box"](self.store, value)
        self.assertIsInstance(ref, AnyRef)
        self.assertIsNone(ref.as_i31(self.store))
        for name in ("get_int63", "typed_get"):
            result = self.exports[name](self.store, ref)
            self.assertIsInstance(result, int)
            self.assertEqual(result, value)
            self.assertEqual(self.exports[name](self.store, Val.anyref(ref)), value)

    def test_array_roundtrip(self):
        ref = self.exports["array"](self.store)
        self.assertIsInstance(ref, AnyRef)
        self.store.gc()
        self.assertEqual(self.exports["array_len"](self.store, ref), 3)

    def test_constructor_accessors(self):
        boxed = self.exports["box"](self.store, (1 << 63) - 1)
        constructor = self.exports["constructor"](self.store, boxed)
        boxed.close()
        self.result.set_value(self.store, constructor)
        constructor.close()
        result = self.result.value(self.store)
        self.assertEqual(self.exports["get_constructor_tag"](self.store, result), 7)
        field = self.exports["get_constructor_field"](self.store, result, 0)
        result.close()
        self.result.set_value(self.store, None)
        self.store.gc()
        self.assertEqual(self.exports["get_int63"](self.store, field), (1 << 63) - 1)

    def test_python_collection_releases_root(self):
        from wasmtime import _ffi as ffi

        with patch.object(ffi, "wasmtime_anyref_unroot", wraps=ffi.wasmtime_anyref_unroot) as unroot:
            ref = self.exports["box"](self.store, 1)
            weak = weakref.ref(ref)
            del ref
            gc.collect()
            self.assertIsNone(weak())
            self.assertEqual(unroot.call_count, 1)

    def test_root_survives_gc_and_other_wrappers_closing(self):
        ref = self.exports["box"](self.store, 123)
        alias = self.exports["identity"](self.store, ref)
        ref.close()
        for _ in range(3):
            gc.collect()
            self.store.gc()
            self.assertEqual(self.exports["get_int63"](self.store, alias), 123)
        alias.close()
        alias.close()
        with self.assertRaises(ValueError):
            self.exports["get_int63"](self.store, alias)

    def test_global_and_table(self):
        ref = self.exports["box"](self.store, 123)
        global_ = self.result
        global_.set_value(self.store, ref)
        from_global = global_.value(self.store)
        self.assertIsInstance(from_global, AnyRef)
        ty = global_.type(self.store).content
        self.assertEqual(ty, ValType.eqref())
        copied = Global(self.store, GlobalType(ty, True), from_global)
        table = Table(self.store, TableType(ValType.eqref(), Limits(1, None)), ref)
        ref.close()
        from_global.close()
        global_.set_value(self.store, None)
        self.store.gc()
        self.assertEqual(self.exports["get_int63"](self.store, copied.value(self.store)), 123)
        self.assertEqual(self.exports["get_int63"](self.store, table.get(self.store, 0)), 123)
        table.set(self.store, 0, None)
        null = table.get(self.store, 0)
        assert isinstance(null, Val)
        self.assertIsNone(null.value)
        self.assertEqual(null.type, ValType.anyref())

    def test_null(self):
        self.assertIsNone(self.exports["identity"](self.store, None))
        self.assertIsNone(self.exports["identity"](self.store, Val.ref_null(ValType.eqref())))
        with self.assertRaises(TypeError):
            self.exports["get_int63"](self.store, None)
        with self.assertRaises(WasmtimeError):
            Val.ref_null(ValType.eqref(nullable=False))

    def test_wrong_store(self):
        ref = self.exports["box"](self.store, 1)
        other_store = Store(self.engine)
        other = Instance(other_store, Module(self.engine, MODULE), []).exports(other_store)["get_int63"]
        assert isinstance(other, Func)
        with self.assertRaisesRegex(ValueError, "different store"):
            other(other_store, ref)
        with self.assertRaisesRegex(ValueError, "different store"):
            ref.as_i31(other_store)
        self.assertEqual(self.exports["get_int63"](self.store, ref), 1)

    def test_wrong_type(self):
        ref = self.exports["other"](self.store)
        with self.assertRaises(WasmtimeError):
            self.exports["typed_get"](self.store, ref)
        with self.assertRaises(TypeError):
            self.exports["get_int63"](self.store, 123)
        with self.assertRaises(TypeError):
            Val.anyref(object())  # type: ignore
        with self.assertRaises(TypeError):
            AnyRef()

    def test_i31(self):
        for value in (0, 1, -1, 0x3fffffff, 0x40000000, 0x7fffffff):
            for ref in (AnyRef.from_i31(self.store, value),
                        self.exports["i31"](self.store, value)):
                unsigned = value & 0x7fffffff
                signed = unsigned if unsigned < 0x40000000 else unsigned - 0x80000000
                self.assertEqual(ref.as_i31(self.store), signed)
                self.assertEqual(ref.as_i31(self.store, signed=False), unsigned)
                self.assertEqual(self.exports["read_i31"](self.store, ref), unsigned)
                ref.close()
        with self.assertRaises(TypeError):
            AnyRef.from_i31(self.store, "not an integer")  # type: ignore

    def test_borrowed_callback_reference_can_escape(self):
        saved = []

        def callback(ref):
            saved.append(ref)
            return ref

        func = Func(self.store, FuncType([ValType.eqref()], [ValType.eqref()]), callback)
        ref = self.exports["box"](self.store, 456)
        returned = func(self.store, ref)
        ref.close()
        returned.close()
        self.store.gc()
        self.assertEqual(self.exports["get_int63"](self.store, saved[0]), 456)

    def test_callback_conversion_failure_releases_roots(self):
        ref = self.exports["box"](self.store, 1)
        func = Func(self.store, FuncType([], [ValType.eqref(), ValType.i32()]),
                    lambda: [ref, "invalid integer"])
        # The C trampoline owns (and drops) partially initialized results when
        # Python returns a trap. Its roots must be distinct from this wrapper.
        with self.assertRaises(TypeError):
            func(self.store)
        self.store.gc()
        self.assertEqual(self.exports["get_int63"](self.store, ref), 1)

    def test_call_conversion_failure_releases_roots(self):
        from wasmtime import _ffi as ffi

        ref = self.exports["box"](self.store, 1)
        func = Func(self.store, FuncType([ValType.eqref(), ValType.i32()], []),
                    lambda a, b: None)
        with patch.object(ffi, "wasmtime_val_unroot", wraps=ffi.wasmtime_val_unroot) as unroot:
            with self.assertRaises(TypeError):
                func(self.store, ref, "invalid integer")
            self.assertEqual(unroot.call_count, 1)
        self.assertEqual(self.exports["get_int63"](self.store, ref), 1)

    def test_import_callback(self):
        saved = []

        def callback(ref):
            saved.append(ref)
            return ref

        func = Func(self.store, FuncType([ValType.eqref()], [ValType.eqref()]), callback)
        module = Module(self.engine, """
          (module
            (type $box (struct (field i64)))
            (import "" "callback" (func $callback (param eqref) (result eqref)))
            (func (export "run") (result i64)
              i64.const 789
              struct.new $box
              call $callback
              ref.cast (ref $box)
              struct.get $box 0))
        """)
        instance = Instance(self.store, module, [func])
        run = instance.exports(self.store)["run"]
        assert isinstance(run, Func)
        self.assertEqual(run(self.store), 789)
        self.store.gc()
        self.assertEqual(self.exports["get_int63"](self.store, saved[0]), 789)

    def test_type_inspection_and_copy_preserves_concrete_type(self):
        ty = self.exports["typed_get"].type(self.store).params[0]
        self.assertEqual(str(ty), "(ref concrete struct)")
        self.assertNotEqual(ty, ValType.eqref(nullable=False))
        copied = FuncType([ty], []).params[0]
        self.assertEqual(ty, copied)
        self.assertNotEqual(ty, self.exports["array_len"].type(self.store).params[0])

    def test_drop_after_store_closed(self):
        ref = self.exports["box"](self.store, 1)
        self.store.close()
        with self.assertRaises(ValueError):
            ref.as_i31(self.store)
        ref.close()

    def test_value_and_abstract_types(self):
        for constructor, name in (
            (ValType.anyref, "any"), (ValType.eqref, "eq"),
            (ValType.i31ref, "i31"), (ValType.structref, "struct"),
            (ValType.arrayref, "array"),
        ):
            ty = constructor()
            self.assertEqual(str(ty), name + "ref")
            self.assertEqual(str(constructor(nullable=False)), "(ref %s)" % name)
            self.assertNotEqual(ty, constructor(nullable=False))
            self.assertEqual(ty, FuncType([ty], []).params[0])
            self.assertIsNone(Val.ref_null(ty).as_anyref())
            with self.assertRaises(TypeError):
                constructor(nullable=1)  # type: ignore
        self.assertNotEqual(ValType.anyref(), ValType.externref())
        self.assertEqual(Val.anyref(None).type, ValType.anyref())
        self.assertIsNone(Val.i32(1).as_anyref())
