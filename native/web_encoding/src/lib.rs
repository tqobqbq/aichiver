//! Thin Python binding to Firefox's standalone Web encoding implementation.
use chardetng::{EncodingDetector, Iso2022JpDetection, Utf8Detection};
use encoding_rs::Encoding;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyfunction]
fn canonical_label(label: &str) -> Option<&'static str> {
    Encoding::for_label(label.as_bytes()).map(Encoding::name)
}

#[pyfunction]
fn decode(py: Python<'_>, body: &[u8], label: &str) -> PyResult<(String, &'static str, bool)> {
    let encoding = Encoding::for_label(label.as_bytes())
        .ok_or_else(|| PyValueError::new_err("unsupported Web encoding label"))?;
    Ok(py.detach(|| {
        let (text, used, had_errors) = encoding.decode(body);
        (text.into_owned(), used.name(), had_errors)
    }))
}

#[pyfunction]
fn detect(py: Python<'_>, body: &[u8]) -> &'static str {
    py.detach(|| {
        let mut detector = EncodingDetector::new(Iso2022JpDetection::Deny);
        // A bounded prefix is enough for statistical detection. Do not pretend
        // a prefix ending inside a multibyte character is the document's EOF.
        let length = body.len().min(65_536);
        detector.feed(&body[..length], length == body.len());
        // No locale, browsing history or site-specific hints in a crawler.
        detector.guess(None, Utf8Detection::Allow).name()
    })
}

#[pymodule]
fn _web_encoding(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(canonical_label, module)?)?;
    module.add_function(wrap_pyfunction!(decode, module)?)?;
    module.add_function(wrap_pyfunction!(detect, module)?)?;
    Ok(())
}
