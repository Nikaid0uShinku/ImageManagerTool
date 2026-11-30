"""Build a single standalone Windows x64 executable for the PySide6 Studio app."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

import PySide6
import shiboken6
from PIL import Image
from studio_version import VERSION, WINDOWS_VERSION

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / ".build"
RUNTIME = Path(sys.base_prefix)
OUTPUT_EXE = ROOT.parent / f"ImageManager-Studio{VERSION}.exe"

APP_MODULES = (
    "qt_app.py",
    "studio_version.py",
    "library.py",
    "metadata.py",
    "comfy_client.py",
    "metadata_index.py",
    "image_batch.py",
    "xy_grid.py",
    "tagger_engine.py",
    "model_download.py",
    "tag_editor.py",
    "editor.py",
    "person_crop.py",
    "media.py",
    "typefaces.py",
    "viewer.py",
    "dialogs.py",
    "gallery.py",
    "motion.py",
    "ui.py",
)

SITE_PACKAGES = (
    "pillow",
    "onnxruntime",
    "numpy",
    "flatbuffers",
    "packaging",
    "protobuf",
    "huggingface_hub",
    "hf-xet",
    "filelock",
    "fsspec",
    "tqdm",
    "pyyaml",
    "typing-extensions",
    "httpx2",
    "httpcore2",
    "anyio",
    "h11",
    "idna",
    "truststore",
    "requests",
    "urllib3",
    "certifi",
    "charset-normalizer",
)

PYSIDE6_ROOT_FILES = (
    "__init__.py",
    "_config.py",
    "_git_pyside_version.py",
    "QtCore.pyd",
    "QtGui.pyd",
    "QtMultimedia.pyd",
    "QtNetwork.pyd",
    "QtNetwork.pyd",
    "QtWidgets.pyd",
    "QtSvg.pyd",
    "Qt6Core.dll",
    "Qt6Gui.dll",
    "Qt6Multimedia.dll",
    "Qt6Network.dll",
    "Qt6Widgets.dll",
    "Qt6Svg.dll",
    "pyside6.abi3.dll",
)

PYSIDE6_PLUGIN_FILES = (
    "plugins/platforms/qwindows.dll",
    "plugins/styles/qmodernwindowsstyle.dll",
    "plugins/iconengines/qsvgicon.dll",
    "plugins/imageformats/qgif.dll",
    "plugins/imageformats/qico.dll",
    "plugins/imageformats/qjpeg.dll",
    "plugins/imageformats/qsvg.dll",
    "plugins/imageformats/qwebp.dll",
    "plugins/multimedia/ffmpegmediaplugin.dll",
    "plugins/multimedia/windowsmediaplugin.dll",
)


def make_icon(path: Path):
    sizes = [(size, size) for size in (16, 24, 32, 48, 64, 128, 256)]
    with Image.open(ROOT / "app-icon-v2.png") as image:
        image.convert("RGBA").save(path, sizes=sizes)


def iter_files(folder: Path, skip: set[str]):
    for file in sorted(folder.rglob("*")):
        if not file.is_file() or file.suffix.lower() in (".pyc", ".pyo", ".pdb"):
            continue
        if any(part.lower() in skip for part in file.relative_to(folder).parts):
            continue
        yield file


def add_unique(archive: zipfile.ZipFile, seen: set[str], src: Path, arc: Path | str):
    key = Path(arc).as_posix()
    lower = key.lower()
    if lower in seen or not src.is_file():
        return
    seen.add(lower)
    archive.write(src, key)


def locate_frame_chrome() -> Path | None:
    for candidate in (
        BUILD / "FrameChrome.dll",
        ROOT / "FrameChrome.dll",
        ROOT.parent / "source code_修改" / ".build" / "FrameChrome.dll",
    ):
        if candidate.is_file():
            return candidate
    return None


def bundle_packages(archive: zipfile.ZipFile, seen: set[str]):
    skipped = {"..", "__pycache__", "tests", "test", "benchmarks", "examples"}
    for name in SITE_PACKAGES:
        try:
            pkg = distribution(name)
        except PackageNotFoundError:
            print(f"[warn] optional package not found: {name}")
            continue
        for entry in pkg.files or ():
            if skipped.intersection(part.lower() for part in entry.parts):
                continue
            if entry.suffix.lower() in (".pyc", ".pyo", ".pdb", ".pyi"):
                continue
            path = Path(str(pkg.locate_file(entry)))
            if path.is_file():
                add_unique(archive, seen, path, Path("Lib/site-packages") / entry)


def bundle_qt(archive: zipfile.ZipFile, seen: set[str]):
    shiboken_dir = Path(shiboken6.__file__).resolve().parent
    for file in shiboken_dir.iterdir():
        if file.is_file() and file.suffix.lower() not in (".pyc", ".pyo", ".pyi", ".lib"):
            add_unique(archive, seen, file, Path("Lib/site-packages/shiboken6") / file.name)

    pyside_dir = Path(PySide6.__file__).resolve().parent
    for rel in PYSIDE6_ROOT_FILES:
        src = pyside_dir / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing required PySide6 runtime file: {src}")
        add_unique(archive, seen, src, Path("Lib/site-packages/PySide6") / rel)

    support_dir = pyside_dir / "support"
    if support_dir.is_dir():
        for file in iter_files(support_dir, {"__pycache__"}):
            add_unique(archive, seen, file, Path("Lib/site-packages/PySide6/support") / file.relative_to(support_dir))

    for rel in PYSIDE6_PLUGIN_FILES:
        src = pyside_dir / rel
        if src.is_file():
            add_unique(archive, seen, src, Path("Lib/site-packages/PySide6") / rel)
    for prefix in ("avcodec", "avformat", "avutil", "swresample", "swscale"):
        for src in pyside_dir.glob(f"{prefix}-*.dll"):
            add_unique(archive, seen, src, Path("Lib/site-packages/PySide6") / src.name)

    # Include minimal dist-info for PySide6/shiboken6 if needed by importlib.metadata
    for folder in pyside_dir.parent.glob("shiboken6*.dist-info"):
        for file in iter_files(folder, set()):
            add_unique(archive, seen, file, Path("Lib/site-packages") / file.relative_to(pyside_dir.parent))


def create_bundle(payload: Path, ico: Path):
    licenses = ROOT / "licenses"
    if not (licenses / "THIRD_PARTY_NOTICES.md").is_file():
        raise FileNotFoundError("Missing licenses/THIRD_PARTY_NOTICES.md")

    seen: set[str] = set()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        # Application code
        for name in APP_MODULES:
            add_unique(archive, seen, ROOT / name, name)
        for file in iter_files(ROOT / "qt_ui", {"__pycache__"}):
            add_unique(archive, seen, file, Path("qt_ui") / file.relative_to(ROOT / "qt_ui"))
        for file in iter_files(licenses, {"__pycache__"}):
            add_unique(archive, seen, file, Path("licenses") / file.relative_to(licenses))

        # Native optional helper DLL for video poster thumbnails
        chrome = locate_frame_chrome()
        if chrome is not None:
            add_unique(archive, seen, chrome, "FrameChrome.dll")

        # Bundled fonts & person segmentation model
        if (ROOT / "fonts").is_dir():
            for asset in sorted((ROOT / "fonts").iterdir()):
                if asset.is_file():
                    add_unique(archive, seen, asset, Path("fonts") / asset.name)
        for name in ("human_segmentation_pphumanseg_2023mar.onnx", "PPHumanSeg-LICENSE.txt"):
            asset = Path("models") / name
            if (ROOT / asset).is_file():
                add_unique(archive, seen, ROOT / asset, asset)
        add_unique(archive, seen, ico, "icon.ico")

        # Local CPython runtime (no tcl/tk needed for Qt!)
        for name in (
            "pythonw.exe",
            "python3.dll",
            "vcruntime140.dll",
            "vcruntime140_1.dll",
            "LICENSE.txt",
            f"python{sys.version_info.major}{sys.version_info.minor}.dll",
        ):
            src = RUNTIME / name
            if src.is_file():
                add_unique(archive, seen, src, name)

        for name in ("Lib", "DLLs"):
            skip = {
                "__pycache__", "site-packages", "test", "tests", "idlelib",
                "turtledemo", "ensurepip", "venv", "pydoc_data",
            }
            if name == "DLLs":
                skip.update(file.name.lower() for file in (RUNTIME / name).glob("_test*"))
            for file in iter_files(RUNTIME / name, skip):
                add_unique(archive, seen, file, file.relative_to(RUNTIME))

        bundle_packages(archive, seen)
        bundle_qt(archive, seen)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT_EXE)
    parser.add_argument("--work-dir", type=Path, default=BUILD)
    args = parser.parse_args()
    build = args.work_dir.resolve()
    output = args.output.resolve()
    build.mkdir(parents=True, exist_ok=True)
    ico = build / "studio_icon.ico"
    payload = build / "studio_bundle.zip"
    make_icon(ico)
    print("Packaging runtime zip...")
    create_bundle(payload, ico)
    print(f"Bundle zip: {payload} ({payload.stat().st_size / 1048576:.1f} MB)")

    with payload.open("rb") as archive:
        fingerprint = hashlib.file_digest(archive, "sha256").hexdigest()[:20]
    info = build / "StudioAssemblyInfo.cs"
    info.write_text(
        f'[assembly: System.Reflection.AssemblyVersion("{WINDOWS_VERSION}")]\n'
        '[assembly: System.Reflection.AssemblyTitle("Image Manager Studio")]\n'
        '[assembly: System.Reflection.AssemblyProduct("Image Manager Studio")]\n'
        f'[assembly: System.Reflection.AssemblyFileVersion("{WINDOWS_VERSION}")]\n'
        f'[assembly: System.Reflection.AssemblyInformationalVersion("{VERSION}")]\n'
        'internal static class StudioBuild {\n'
        f'    internal const string RuntimeKey = "{VERSION}-{fingerprint}";\n'
        '}\n',
        encoding="utf-8",
    )

    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    built = build / "ImageManager-Studio.exe"
    subprocess.run(
        [
            str(csc),
            "/nologo",
            "/codepage:65001",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            f"/out:{built}",
            f"/win32icon:{ico}",
            f"/resource:{payload},bundle",
            "/reference:System.IO.Compression.dll",
            "/reference:System.Windows.Forms.dll",
            str(ROOT / "LauncherQt.cs"),
            str(info),
        ],
        check=True,
    )
    shutil.copy2(built, output)
    print(f"Built: {output} ({output.stat().st_size / 1048576:.1f} MB)")


if __name__ == "__main__":
    main()
