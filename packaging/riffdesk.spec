# PyInstaller spec for Riffdesk (formerly daw2score): one folder (Windows) or Riffdesk.app (macOS), no console.
# Built by packaging/build.py, which first prepares build/node/<node binary> (DAW2SCORE_NODE) and
# build/licenses, then wraps the result in an installer (.exe) or a disk image (.dmg).
import glob, os, sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
SRC = os.path.join(ROOT, "gp_export")
MAC = sys.platform == "darwin"
VERSION = os.environ["DAW2SCORE_VERSION"]

# every module of gp_export: many are imported lazily (tempo, sections, add_backing...)
own = [os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(SRC, "*.py"))]
own = [m for m in own if m != "gui"]

gp7 = os.path.join(SRC, "gp7")
datas = [
    (os.path.join(SRC, "drum_maps"), "drum_maps"),
    (os.path.join(SRC, "assets"), "assets"),
    (os.path.join(gp7, "gp5togp.mjs"), "gp7"),
    (os.path.join(gp7, "dumpscore.mjs"), "gp7"),     # score reader of the player (score.py)
    (os.path.join(SRC, "models"), "models"),          # Demucs ONNX separation model (separate.py)
    (os.path.join(gp7, "package.json"), "gp7"),
    (os.path.join(gp7, "node_modules"), os.path.join("gp7", "node_modules")),
    (os.path.join(ROOT, "build", "licenses"), "licenses"),
]
if os.path.exists(os.path.join(SRC, "cloud_config.json")):  # band server address + public key (cloud.py), git-ignored
    datas.append((os.path.join(SRC, "cloud_config.json"), "."))
datas += collect_data_files("basic_pitch")  # ONNX model
datas += collect_data_files("librosa")      # lazy_loader .pyi stubs, example data index
datas += collect_data_files("resampy")      # filters
datas += collect_data_files("mir_eval")
datas += collect_data_files("reportlab")     # one-pager PDF (onepager.py): fonts, rl_settings
binaries = [(os.environ["DAW2SCORE_NODE"], "gp7")]  # Node.js for alphaTab (exporter.to_gp7)

hidden = own + collect_submodules("basic_pitch", filter=lambda n: "train" not in n and "visualize" not in n)
hidden += ["sklearn.utils._typedefs", "scipy.special.cython_special"]
hidden += collect_submodules("reportlab.pdfbase") + collect_submodules("reportlab.lib")
hidden += ["sounddevice", "_sounddevice_data", "soxr"]  # player audio out (imported lazily)
datas += collect_data_files("_sounddevice_data")  # PortAudio library (macOS / Windows wheels)
# lyrics recognition (lyrics.py, imported lazily): faster-whisper (+ its Silero VAD models), CTranslate2's
# native library, tokenizers, PyAV (imported by faster_whisper); the Whisper model itself is downloaded
# on first use into APP_DIR/models/whisper
hidden += collect_submodules("faster_whisper") + ["ctranslate2", "tokenizers", "huggingface_hub", "av"]
datas += collect_data_files("faster_whisper")
from PyInstaller.utils.hooks import collect_dynamic_libs  # noqa: E402
binaries += [b for b in collect_dynamic_libs("ctranslate2") if "cudnn" not in b[0].lower()]  # CPU only

a = Analysis(
    [os.path.join(SRC, "gui.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tensorflow", "tflite_runtime", "coremltools", "torch", "matplotlib", "IPython", "tkinter",
              "PyInstaller", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Riffdesk",
    console=False,
    icon=os.path.join(SRC, "assets", "daw2score.icns" if MAC else "daw2score.ico"),
    version=None if MAC else os.path.join(ROOT, "build", "version_info.txt"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="Riffdesk")
if MAC:
    app = BUNDLE(
        coll,
        name="Riffdesk.app",
        icon=os.path.join(SRC, "assets", "daw2score.icns"),
        bundle_identifier="io.github.turtlem.riffdesk",
        version=VERSION,
        info_plist={
            "CFBundleName": "Riffdesk",
            "CFBundleDisplayName": "Riffdesk",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHumanReadableCopyright": "MIT License, (c) turtlem",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            # projects can be dropped on the Dock icon / opened with the app
            "CFBundleDocumentTypes": [
                {"CFBundleTypeName": "REAPER project", "CFBundleTypeExtensions": ["rpp"], "CFBundleTypeRole": "Viewer",
                 "LSHandlerRank": "Alternate"},
                {"CFBundleTypeName": "DAWproject", "CFBundleTypeExtensions": ["dawproject"], "CFBundleTypeRole": "Viewer",
                 "LSHandlerRank": "Alternate"},
                {"CFBundleTypeName": "Riffdesk playlist", "CFBundleTypeExtensions": ["riffdesk"],
                 "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Owner"},
                {"CFBundleTypeName": "Guitar Pro", "CFBundleTypeExtensions": ["gp", "gpx", "gp5", "gp4", "gp3"],
                 "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Alternate"},
                {"CFBundleTypeName": "Folder", "LSItemContentTypes": ["public.folder"], "CFBundleTypeRole": "Viewer",
                 "LSHandlerRank": "None"},
            ],
        },
    )
