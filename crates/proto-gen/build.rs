//! Generates the Rust types for `proto/quant/v1/*.proto`.
//!
//! A build script is allowed to abort the build with a panic when its inputs
//! are unusable: there is no caller to return an error to, and cargo reports
//! the message next to the failing crate. The lint that forbids `expect` in
//! library code therefore does not apply to this file.

#![allow(clippy::expect_used)]

use std::path::{Path, PathBuf};

fn main() {
    let manifest_dir = PathBuf::from(
        std::env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR is always set by cargo"),
    );
    let repo_root = manifest_dir
        .parent()
        .and_then(Path::parent)
        .expect("crates/proto-gen must live two levels below the repo root")
        .to_path_buf();
    let proto_dir = repo_root.join("proto");

    let protoc = protoc_bin_vendored::protoc_bin_path().expect("vendored protoc is unavailable");

    let mut protos = Vec::new();
    collect_protos(&proto_dir, &mut protos);
    assert!(
        !protos.is_empty(),
        "no .proto files found under {}",
        proto_dir.display()
    );
    protos.sort();

    for proto in &protos {
        println!("cargo:rerun-if-changed={}", proto.display());
    }
    println!("cargo:rerun-if-changed={}", proto_dir.display());

    let mut config = tonic_prost_build::Config::new();
    config.protoc_executable(protoc);

    tonic_prost_build::configure()
        .build_server(true)
        .build_client(true)
        .protoc_arg("--experimental_allow_proto3_optional")
        .compile_with_config(config, &protos, &[proto_dir])
        .expect("failed to compile protocol definitions");
}

/// Recursively collect every `.proto` file below `dir`.
fn collect_protos(dir: &Path, found: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_protos(&path, found);
        } else if path.extension().is_some_and(|ext| ext == "proto") {
            found.push(path);
        }
    }
}
