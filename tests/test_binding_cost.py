"""The same live-address and alias checks apply at every relocation count."""
from hashlib import sha256
import marshal
import sys
from types import ModuleType

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")


@pytest.mark.parametrize("count", [8, 9])
@pytest.mark.parametrize("change", ["valid", "sha256", "checksum", "duplicate", "alias"])
def test_small_and_large_binding_tables(tmp_path, monkeypatch, count, change):
    from _recompyler_adapter import adapter
    from recompyler.ir import typed_cache

    module = ModuleType("__main__")
    exec("def calc(x, y): return (x + y) * y + 3", vars(module))
    with typed_cache.TrainingRun() as training:
        for _ in range(100):
            module.calc(1, 2)
    assert training.publish(["__main__"], tmp_path, modules={"__main__": module})["published"] == 1
    path, = tmp_path.glob("*.typed-module")
    original = path.read_bytes()
    end = 36 + int.from_bytes(original[:4], "little")
    signature, name, _, index = marshal.loads(original[36:end], allow_code=False)
    selector, = index
    root, groups = index[selector]
    (code_path, digest, entries, direct), = groups
    (event, pc, (offset, size, _)), = entries
    start = end + offset
    payload = marshal.loads(original[start:start + size], allow_code=False)
    objects = payload[6]
    # Extend only the metadata. The executable bytes remain exactly as
    # published by the trainer. Even unused bindings must pass validation.
    assert [["code"]] in objects.values()
    while len(objects) < count - 1:
        i = len(objects)
        objects[f"added_{i}"] = [["value", marshal.dumps(10000 + i).hex()]]
    if change == "duplicate":
        objects["last"] = [["code"]]
    else:
        owner = ["qualified", "__main__", "calc", "function"]
        objects["last"] = [owner, ["globals"] if change == "alias" else owner]
    assert len(objects) == count
    body = marshal.dumps(payload)
    checksum = sha256(body).digest() if change == "sha256" else adapter.cache_payload_digest(body)
    if change == "checksum":
        checksum = bytes([checksum[0] ^ 1]) + checksum[1:]
    record = (0, len(body), checksum)
    index[selector] = root, ((code_path, digest, ((event, pc, record),), direct),)
    header = marshal.dumps((signature, name, len(body), index))
    pack = len(header).to_bytes(4, "little") + sha256(header).digest() + header + body
    path.write_bytes(pack)

    monkeypatch.setitem(sys.modules, "__main__", module)
    valid = change in ("valid", "sha256")
    for _ in range(2):
        session = adapter.open_warm_cache(("__main__",), str(tmp_path))
        try:
            assert session.stats["registered"] == 1
            assert module.calc(2, 4) == 27
            assert session.stats["loaded"] == int(valid)
            assert session.stats["rejected"] == int(not valid)
        finally:
            session.close()
    assert path.read_bytes() == pack
