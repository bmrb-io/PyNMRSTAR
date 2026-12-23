fn main() {
    // Make PyO3's description of the interpreter being built for (PyPy, GraalPy, Py_GIL_DISABLED,
    //  Py_3_x) available as #[cfg] attributes, for the code which reads lists and writes strings
    //  in place where the interpreter allows it
    pyo3_build_config::use_pyo3_cfgs();

    // Building with RUSTFLAGS="--cfg pynmrstar_portable" leaves out everything specific to an
    //  architecture or an interpreter, so that the code used in their place can be tested anywhere
    println!("cargo:rustc-check-cfg=cfg(pynmrstar_portable)");
}
