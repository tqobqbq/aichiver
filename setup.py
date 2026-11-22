"""Build the pinned Chromium MIME routines as a CPython extension."""
from pathlib import Path
import hashlib
import json

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class ChromiumBuild(build_ext):
    def build_extensions(self):
        root = Path(__file__).parent / "third_party/chromium"
        manifest = json.loads((root / "manifest.json").read_text())
        upstream = root / "upstream"
        for name, expected in manifest["files"].items():
            if hashlib.sha256((upstream / name).read_bytes()).hexdigest() != expected:
                raise RuntimeError(f"Pinned Chromium source changed: {name}")
        output = Path(self.build_temp) / "chromium"
        output.mkdir(parents=True, exist_ok=True)
        # Extract complete upstream C++ definitions verbatim. Only the dependency
        # preambles and unrelated browser/filename/platform code are excluded.
        sniff = (upstream / "net/base/mime_sniffer.cc").read_text()
        mime = (upstream / "net/base/mime_util.cc").read_text()
        disposition = (upstream / "net/http/http_content_disposition.cc").read_text()
        parts = {
            "sniffer.inc": sniff[sniff.index("namespace net {"):],
            "mime_mapping.inc": mime[mime.index("struct MimeInfo {"):mime.index("static base::FilePath::StringType StringToFilePathStringType(")],
            "disposition.inc": disposition[disposition.index("std::string_view HttpContentDisposition::ConsumeDispositionType("):disposition.index("// http://tools.ietf.org/html/rfc6266")],
        }
        for name, body in parts.items():
            (output / name).write_text("// Chromium Authors; see third_party/chromium/upstream/LICENSE.\n" + body)
        for extension in self.extensions:
            extension.include_dirs.extend([str(output.resolve()), str(upstream.resolve())])
            extension.define_macros.append(("CHROMIUM_REVISION", '"' + manifest["revision"] + '"'))
        super().build_extensions()


setup(
    ext_modules=[Extension(
        "aichiver._chromium_types", ["native/chromium_types.cc"],
        include_dirs=["native"], language="c++", extra_compile_args=["-std=c++23"],
    )],
    cmdclass={"build_ext": ChromiumBuild},
)
