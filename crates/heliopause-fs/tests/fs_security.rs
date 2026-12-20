// SPDX-License-Identifier: Apache-2.0
use std::fs;
use std::path::Path;

#[test]
fn workspace_manifests_have_zero_http_client_crates_and_apache_license() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let root = fs::read_to_string(dir.join("../../Cargo.toml")).unwrap();
    let krate = fs::read_to_string(dir.join("Cargo.toml")).unwrap();
    assert!(root.contains("license = \"Apache-2.0\""));
    for bad in ["reqwest", "ureq", "hyper", "isahc", "surf", "attohttpc"] {
        assert!(
            !root.contains(bad) && !krate.contains(bad),
            "forbidden crate {bad}"
        );
    }
}
