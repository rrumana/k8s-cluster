fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut config = prost_build::Config::new();
    config.type_attribute(".", "#[derive(serde::Serialize, serde::Deserialize)]");
    config.compile_protos(&["proto/session.proto", "proto/a2a.proto"], &["proto"])?;
    println!("cargo:rerun-if-changed=proto");
    Ok(())
}
