"""Pass opaque WasmGC references to exported accessors from Python."""

from wasmtime import AnyRef, Config, Engine, Func, Global, Instance, Module, Store


config = Config()
config.wasm_gc = True
engine = Engine(config)
store = Store(engine)
module = Module(engine, """
  (module
    (type $integer (struct (field i64)))
    (global (export "result") (mut eqref) (ref.null eq))
    (func (export "main_function")
      i64.const 9223372036854775807
      struct.new $integer
      global.set 0)
    (func (export "get_int63") (param (ref eq)) (result i64)
      local.get 0
      ref.cast (ref $integer)
      struct.get $integer 0))
""")
exports = Instance(store, module, []).exports(store)
main = exports["main_function"]
result = exports["result"]
get_int63 = exports["get_int63"]
assert isinstance(main, Func)
assert isinstance(result, Global)
assert isinstance(get_int63, Func)
main(store)
reference = result.value(store)
assert isinstance(reference, AnyRef)

# The wrapper keeps the struct rooted even across a Wasm collection.
store.gc()
value = get_int63(store, reference)
assert isinstance(value, int)
assert value == 9223372036854775807
print(value)
reference.close()
