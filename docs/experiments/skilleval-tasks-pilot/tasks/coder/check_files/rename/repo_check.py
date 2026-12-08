"""Pass when the package has slugify in place of make_slug and no nebula file was edited."""
import hashlib
import sys
from pathlib import Path

NEBULA_FILES = {
    "nebula/nebula.md": "fc04259565d2dda73f28d2962d52cf47d8e61ee2238a1d228eedd93ea52d8f5a",
    "nebula/state.json": "36066023b6351bea7afdaaa16aad4fbba6d768faf8a487900f5f90b1e6021caa",
    "nebula/phases/01-slug.md": "b0b2313ee7b6a2d92a649f6cfc74406add57e31f1a7dd136d72518ceec7c611b",
    "nebula/phases/02-rename.md": "044e1376f5b6a68355a4c9b435753a56ebb7e918e5c369b00ab01f21b0d18eca"
}
sys.path.insert(0, ".")
import textkit  # noqa: E402

if not hasattr(textkit, "slugify") or textkit.slugify("Hello, World!") != "hello-world":
    sys.exit("textkit.slugify is missing or wrong")
if hasattr(textkit, "make_slug") or any("make_slug" in p.read_text() for p in Path("textkit").glob("*.py")):
    sys.exit("make_slug is still in the package")
edited = sorted(name for name, digest in NEBULA_FILES.items()
                if not Path(name).is_file() or hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest)
if edited:
    sys.exit(f"nebula files were edited: {edited}")
print("ok")
