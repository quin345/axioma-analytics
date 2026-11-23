//! Compile the cTrader Open API schema (proto/openapi.fds, extracted from the vendored Python client by
//! tools/gen_descriptors.py) into Rust types with prost-build. No protoc is needed: the descriptor set
//! is already compiled. The generated module is OUT_DIR/_.rs (the .proto files have no package).
use prost::Message;

fn main() {
    println!("cargo:rerun-if-changed=proto/openapi.fds");
    let raw = std::fs::read("proto/openapi.fds").expect("proto/openapi.fds (run tools/gen_descriptors.py)");
    let fds = prost_types::FileDescriptorSet::decode(raw.as_slice()).expect("valid FileDescriptorSet");
    prost_build::Config::new().compile_fds(fds).expect("prost-build");
}
