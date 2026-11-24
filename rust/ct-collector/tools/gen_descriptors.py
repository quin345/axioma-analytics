"""Extract the cTrader Open API schema from the vendored Python client into proto/openapi.fds.

The .proto sources are not in the repo, but every generated module
ctrader_collector/collector/ctrader_open_api/messages/*_pb2.py embeds its serialized
FileDescriptorProto. This writes them, in dependency order, as one FileDescriptorSet (binary), which
build.rs compiles with prost-build (no protoc needed). Reads the Python files only.

    /root/axioma-analytics/venv/bin/python rust/ct-collector/tools/gen_descriptors.py
"""
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.dirname(HERE)
ROOT = os.path.abspath(os.path.join(CRATE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ctrader_collector", "collector"))
sys.dont_write_bytecode = True

from google.protobuf import descriptor_pb2  # noqa: E402

from ctrader_open_api.messages import (  # noqa: E402
    OpenApiCommonMessages_pb2,
    OpenApiCommonModelMessages_pb2,
    OpenApiMessages_pb2,
    OpenApiModelMessages_pb2,
)

MODULES = [OpenApiCommonModelMessages_pb2, OpenApiCommonMessages_pb2, OpenApiModelMessages_pb2, OpenApiMessages_pb2]


def main():
    fds = descriptor_pb2.FileDescriptorSet()
    for m in MODULES:
        fdp = descriptor_pb2.FileDescriptorProto()
        m.DESCRIPTOR.CopyToProto(fdp)
        fds.file.append(fdp)
    data = fds.SerializeToString(deterministic=True)
    out = os.path.join(CRATE, "proto", "openapi.fds")
    with open(out, "wb") as f:
        f.write(data)
    print(f"{out}: {len(fds.file)} files, {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:16]}")
    for f in fds.file:
        print(f"  {f.name} syntax={f.syntax or 'proto2'} package={f.package!r} messages={len(f.message_type)} enums={len(f.enum_type)}")


if __name__ == "__main__":
    main()
