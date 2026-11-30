"""Build an offline Windows x64 preview using the installed CPython 3.12 runtime and wheels."""
import base64
import csv
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parent
PACKAGES = ("wx4py", "pywin32", "comtypes", "pyperclip", "markdown", "beautifulsoup4",
            "pillow", "soupsieve", "typing_extensions")
SOURCES = ("test_xiaoq.py", "chat_backend.py", "group_bot.py", "reply_policy.py",
           "test_group_assistant.py", "TestDeepSeek.cs", "AssistantWindow.cs", "build_preview.py",
           "assistant.ico", "assistant.manifest", "assistant.config", "README.md", "requirements.txt")
EXECUTABLES = ("XiaoqAssistant.exe", "CheckDeepSeek.exe", "TestDeepSeek.exe")


def add_runtime(archive, runtime):
    for name in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        archive.write(runtime / name, "runtime/" + name)
    for folder in ("Lib", "DLLs"):
        for directory, subdirs, files in os.walk(runtime / folder):
            subdirs[:] = [d for d in subdirs if d not in {"site-packages", "__pycache__", "test", "tests", "idlelib"}]
            for name in files:
                file = Path(directory, name)
                if file.suffix.lower() not in {".pyc", ".pyo", ".pdb", ".log"}:
                    archive.write(file, "runtime/" + file.relative_to(runtime).as_posix())
    archive.writestr("runtime/python312._pth", ".\nDLLs\nLib\n..\nimport site\n")


def add_wheels(archive):
    vendor = ROOT / ".wechat-listener"
    written = set()
    for package in PACKAGES:
        record, = vendor.glob(package + "-*.dist-info/RECORD")
        with record.open(encoding="utf-8", newline="") as listing:
            for name, digest, _ in csv.reader(listing):
                path = PurePosixPath(name)
                if (path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts
                        or path.suffix in {".pyc", ".pyo"} or name in written):
                    continue
                file = vendor / path
                if not file.resolve().is_relative_to(vendor.resolve()):
                    raise ValueError("Unexpected dependency path: " + name)
                if digest.startswith("sha256="):
                    actual = base64.urlsafe_b64encode(hashlib.sha256(file.read_bytes()).digest()).rstrip(b"=")
                    if actual.decode() != digest[7:]:
                        raise ValueError("Dependency differs from installed wheel: " + name)
                archive.write(file, ".wechat-listener/" + path.as_posix())
                written.add(name)


def build():
    if (os.name != "nt" or sys.version_info[:2] != (3, 12)
            or platform.machine().lower() not in {"amd64", "x86_64"} or sys.maxsize <= 2**32):
        raise SystemExit("请使用 Windows x64 版 CPython 3.12 构建。")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temporary:
        stage = Path(temporary)
        exe = stage / "XiaoqAssistant.exe"
        compiler = Path(os.environ["WINDIR"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/codepage:65001", "/win32icon:assistant.ico",
                        "/win32manifest:assistant.manifest",
                        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                        "/reference:System.Security.dll", "/out:" + str(exe), "TestDeepSeek.cs",
                        "AssistantWindow.cs"], cwd=ROOT, check=True)
        output = stage / "XiaoqAssistant-Windows-x64.zip"
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
            archive.write(exe, exe.name)
            archive.write(ROOT / "assistant.config", exe.name + ".config")
            for name in SOURCES:
                archive.write(ROOT / name, name)
            archive.write(ROOT / "试用说明.md", "试用说明.md")
            add_runtime(archive, Path(sys.base_prefix))
            add_wheels(archive)
        # Check the artifact itself using only fixture messages and no API credentials.
        verify = stage / "unpacked"
        with zipfile.ZipFile(output) as archive:
            archive.extractall(verify)
        python = str(verify / "runtime" / "python.exe")
        subprocess.run([python, "-B", "-X", "utf8", "-m", "unittest", "-q", "test_group_assistant"],
                       cwd=verify, check=True)
        imports = ("import site,sys; from pathlib import Path; "
                   "root=Path(sys.executable).resolve().parent.parent; "
                   "site.addsitedir(str(root/'.wechat-listener')); import ssl,win32gui,comtypes.client; "
                   "comtypes.client.gen_dir=None; "
                   "from wx4py.features.messaging.listener import _read_visible_items; "
                   "from wx4py.core import uiautomation; from test_xiaoq import disable_automatic_focus; "
                   "assert disable_automatic_focus(uiautomation); "
                   "assert Path(ssl.__file__).is_relative_to(root) and Path(win32gui.__file__).is_relative_to(root)")
        subprocess.run([python, "-B", "-X", "utf8", "-c", imports], cwd=stage, check=True)
        os.replace(output, dist / output.name)
        for name in EXECUTABLES:
            config = stage / (name + ".config")
            shutil.copyfile(ROOT / "assistant.config", config)
            os.replace(config, ROOT / config.name)
            copy = stage / ("install-" + name)
            shutil.copyfile(exe, copy)
            try:
                os.replace(copy, ROOT / name)
            except PermissionError:
                alternate = Path(name).stem + "-updated.exe"
                os.replace(copy, ROOT / alternate)
                sidecar = stage / (alternate + ".config")
                shutil.copyfile(ROOT / "assistant.config", sidecar)
                os.replace(sidecar, ROOT / sidecar.name)
                print(f"{name} 无法覆盖，新版另存为 {alternate}")
        print(dist / output.name)


if __name__ == "__main__":
    build()
