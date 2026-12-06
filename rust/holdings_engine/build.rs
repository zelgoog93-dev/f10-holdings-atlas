fn main() {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("gnu") {
            // GNU import libraries are order-sensitive; rustc-link-arg is emitted
            // after Rust dependencies, where DuckDB's Restart Manager references exist.
            println!("cargo:rustc-link-arg=-lrstrtmgr");
        } else {
            println!("cargo:rustc-link-lib=rstrtmgr");
        }
    }
}
