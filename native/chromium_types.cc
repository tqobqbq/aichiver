#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include "chromium_support.h"
#include "net/base/mime_sniffer.h"

#include "sniffer.inc"
namespace net {
#include "mime_mapping.inc"
#include "disposition.inc"
}  // namespace net

static PyObject* sniff(PyObject*, PyObject* args) {
  const char *scheme, *path, *hint, *nosniff, *content;
  Py_ssize_t length;
  if (!PyArg_ParseTuple(args, "ssssy#", &scheme, &path, &hint, &nosniff, &content, &length)) return nullptr;
  if (length > net::kMaxBytesToSniff) {
    PyErr_SetString(PyExc_ValueError, "Chromium sniff prefix exceeds kMaxBytesToSniff");
    return nullptr;
  }
  try {
    GURL url(scheme, path);
    net::HttpResponseHeaders headers(nosniff);
    std::string mime = hint;
    bool enough = true;
    if (net::ShouldSniffMimeType(url, &headers, hint)) {
      enough = net::SniffMimeType(std::string_view(content, length), url, hint,
          net::ForceSniffFileUrlsForHtml::kDisabled, &mime);
    }
    return Py_BuildValue("sN", mime.c_str(), PyBool_FromLong(enough));
  } catch (const std::exception& error) {
    PyErr_SetString(PyExc_RuntimeError, error.what());
    return nullptr;
  }
}

static PyObject* extension_mime(PyObject*, PyObject* arg) {
  const char* extension = PyUnicode_AsUTF8(arg);
  if (!extension) return nullptr;
  auto mime = net::FindMimeType(net::kPrimaryMappings, extension);
  if (!mime) mime = net::FindMimeType(net::kSecondaryMappings, extension);
  if (!mime) Py_RETURN_NONE;
  return PyUnicode_FromStringAndSize(mime->data(), mime->size());
}

static PyObject* attachment(PyObject*, PyObject* arg) {
  Py_ssize_t length;
  const char* raw = PyUnicode_AsUTF8AndSize(arg, &length);
  if (!raw) return nullptr;
  try {
    // EnumerateHeader/ValuesIterator use the first comma-separated value.
    // Only the token before ';' is consumed here: truncating a later quoted
    // filename at a comma cannot change that token (we never decode filenames).
    net::HttpContentDisposition disposition;
    std::string_view header(raw, length);
    disposition.ConsumeDispositionType(header.substr(0, header.find(',')));
    return PyBool_FromLong(disposition.is_attachment());
  } catch (const std::exception& error) {
    PyErr_SetString(PyExc_RuntimeError, error.what());
    return nullptr;
  }
}

static PyMethodDef methods[] = {
  {"sniff", sniff, METH_VARARGS, "Chromium ShouldSniffMimeType + SniffMimeType."},
  {"extension_mime", extension_mime, METH_O, "Chromium well-known extension mappings and lookup."},
  {"is_attachment", attachment, METH_O, "Chromium Content-Disposition type decision."},
  {nullptr, nullptr, 0, nullptr}
};
static PyModuleDef module = {PyModuleDef_HEAD_INIT, "_chromium_types", nullptr, -1, methods};
PyMODINIT_FUNC PyInit__chromium_types() {
  PyObject* result = PyModule_Create(&module);
  if (!result) return nullptr;
  PyModule_AddIntConstant(result, "MAX_SNIFF_BYTES", net::kMaxBytesToSniff);
  PyModule_AddStringConstant(result, "REVISION", CHROMIUM_REVISION);
  return result;
}
