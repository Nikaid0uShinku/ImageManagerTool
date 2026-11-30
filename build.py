"""Build a single Windows x64 executable with the local CPython and Pillow runtime."""

import hashlib
import os
import struct
import subprocess
import sys
import winreg
import zipfile
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / ".build"
RUNTIME = Path(sys.base_prefix)
APPS = ("app.py", "metadata.py", "editor.py", "gallery.py", "category_ui.py", "dialogs.py", "pane_drag.py",
        "viewer.py", "typefaces.py", "library.py", "ui.py", "motion.py", "tag_editor.py", "person_crop.py", "media.py")
INFERENCE_PACKAGES = ("onnxruntime", "numpy", "flatbuffers", "packaging", "protobuf")


def icon(path):
    image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, fill="#1a3156")
    draw.rounded_rectangle((52, 59, 204, 197), radius=19, fill="#b5d3ff")
    draw.rounded_rectangle((62, 69, 194, 187), radius=12, fill="#233d65")
    draw.ellipse((143, 83, 176, 116), fill="#b5d3ff")
    draw.polygon([(65, 174), (106, 114), (134, 149), (157, 128), (191, 174), (184, 185), (72, 185)],
                 fill="#b5d3ff")
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def files(folder, skip):
    for file in sorted(folder.rglob("*")):
        if not file.is_file() or file.suffix in (".pyc", ".pyo"):
            continue
        if any(part.lower() in skip for part in file.relative_to(folder).parts):
            continue
        yield file


def build_chrome():
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    install = subprocess.check_output([str(vswhere), "-latest", "-products", "*", "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"], text=True).strip()
    vc = max((Path(install) / "VC/Tools/MSVC").iterdir(), key=lambda p: tuple(map(int,p.name.split("."))))
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                        access=winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as key:
        sdk = Path(winreg.QueryValueEx(key, "KitsRoot10")[0])
    ver = max((p.name for p in (sdk/"Include").iterdir() if (p/"um/windows.h").exists()),
              key=lambda s: tuple(map(int,s.split("."))))
    inc = [vc/"include", *(sdk/"Include"/ver/n for n in ("shared","um","ucrt"))]
    libs = [vc/"lib/x64", *(sdk/"Lib"/ver/n/"x64" for n in ("um","ucrt"))]
    subprocess.run([str(vc/"bin/Hostx64/x64/cl.exe"), "/nologo", "/O2", "/MT", "/LD",
                    *("/I"+str(p) for p in inc), str(ROOT/"FrameChrome.c"), "/link",
                    *("/LIBPATH:"+str(p) for p in libs), "user32.lib", "comctl32.lib", "shell32.lib", "ole32.lib", "gdi32.lib",
                    "/OUT:FrameChrome.dll"], cwd=BUILD, check=True)


def build_player(csc):
    wpf = csc.parent / "WPF"
    references = [wpf / name for name in ("WindowsBase.dll", "PresentationCore.dll", "PresentationFramework.dll")]
    references.append(csc.parent / "System.Xaml.dll")
    subprocess.run([str(csc), "/nologo", "/codepage:65001", "/target:winexe", "/platform:x64", "/optimize+",
                    f"/out:{BUILD / 'MediaPlayer.exe'}",
                    *(f"/reference:{path}" for path in references), str(ROOT / "MediaPlayer.cs")], check=True)


def bundle_inference(archive):
    skipped = {"..", "__pycache__", "tests", "test", "benchmarks"}
    for name in INFERENCE_PACKAGES:
        try:
            package = distribution(name)
        except PackageNotFoundError as error:
            raise SystemExit("Install the inference runtime with python -m pip install onnxruntime") from error
        for entry in package.files or ():
            if skipped.intersection(part.lower() for part in entry.parts) or entry.suffix in (".pyc", ".pyo", ".pdb"):
                continue
            path = package.locate_file(entry)
            if path.is_file():
                archive.write(path, Path("Lib/site-packages") / entry)
    for name in ("human_segmentation_pphumanseg_2023mar.onnx", "PPHumanSeg-LICENSE.txt"):
        asset = Path("models") / name
        archive.write(ROOT / asset, asset)


def bundle(path, ico):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in APPS:
            archive.write(ROOT / name, name)
        archive.write(BUILD/"FrameChrome.dll", "FrameChrome.dll")
        archive.write(BUILD/"MediaPlayer.exe", "MediaPlayer.exe")
        for asset in sorted((ROOT/"fonts").iterdir()):
            archive.write(asset, "fonts/"+asset.name)
        archive.write(ico, "icon.ico")
        for name in ("pythonw.exe", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt",
                     f"python{sys.version_info.major}{sys.version_info.minor}.dll"):
            archive.write(RUNTIME / name, name)
        for name in ("Lib", "tcl", "DLLs"):
            skip = {"__pycache__", "site-packages", "test", "tests", "idlelib", "turtledemo", "ensurepip", "venv"}
            if name == "DLLs":
                skip.update(file.name.lower() for file in (RUNTIME / name).glob("_test*"))
            for file in files(RUNTIME / name, skip):
                archive.write(file, file.relative_to(RUNTIME))
        pillow = Path(Image.__file__).resolve().parent
        for file in files(pillow, {"__pycache__"}):
            archive.write(file, Path("Lib/site-packages/PIL") / file.relative_to(pillow))
        for folder in pillow.parent.glob("pillow*.dist-info"):
            for file in files(folder, set()):
                archive.write(file, Path("Lib/site-packages") / file.relative_to(pillow.parent))
        bundle_inference(archive)


def main():
    BUILD.mkdir(exist_ok=True)
    ico, payload = BUILD / "icon.ico", BUILD / "bundle.zip"
    build_chrome()
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    build_player(csc)
    icon(ico)
    bundle(payload, ico)
    components = struct.unpack(">4H", hashlib.sha256(payload.read_bytes()).digest()[:8])
    version = ".".join(str(value % 65535) for value in components)
    info = BUILD / "AssemblyInfo.cs"
    info.write_text(f'[assembly: System.Reflection.AssemblyVersion("{version}")]\n'
                    '[assembly: System.Reflection.AssemblyTitle("Image Manager")]\n'
                    '[assembly: System.Reflection.AssemblyProduct("Image Manager")]\n'
                    '[assembly: System.Reflection.AssemblyFileVersion("3.12.0.0")]\n', encoding="utf-8")
    output = BUILD / "ImageManager.exe"
    subprocess.run([str(csc), "/nologo", "/codepage:65001", "/target:winexe", "/platform:x64",
                    "/optimize+", f"/out:{output}", f"/win32icon:{ico}", f"/resource:{payload},bundle",
                    "/reference:System.IO.Compression.dll", "/reference:System.Windows.Forms.dll",
                    str(ROOT / "Launcher.cs"), str(info)], check=True)
    print(f"{output} ({output.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
