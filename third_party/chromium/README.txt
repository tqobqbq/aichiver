Chromium MIME classification subset
==================================

manifest.json pins the upstream commit and SHA-256 of every copied file.
upstream/ contains unchanged sources, tests and their BSD license.

setup.py compiles the complete MIME sniffer's C++ definitions, the well-known
MIME mapping tables and their FindMimeType routine, and the original
HttpContentDisposition::ConsumeDispositionType definition. Definitions are
extracted verbatim at build time, after checking all source hashes. No MIME
decision algorithm is translated into Python. Filename decoding, OS MIME
preferences, browser rendering/plugins and the rest of Chromium are not built.

native/chromium_support.h supplies the narrow dependency interface: ASCII
string operations, spans, invariant checks, a first-header view, and accessors
for the host's already parsed HTTP URL scheme/path. It is not Chromium's URL
parser, HTTP stack or browser. The project maps MIME facts and download intent
to its own page/resource/attachment policy separately.

Build with the normal system-environment install:
  python3 -m pip install -e . --no-build-isolation --no-deps --break-system-packages

Requires a C++23 compiler and Python development headers. The extension is
required; there is no silent Python fallback and no runtime source download.
