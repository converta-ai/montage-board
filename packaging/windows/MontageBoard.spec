from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent.parent
a = Analysis(
    [str(root / "desktop.py")],
    pathex=[str(root)],
    datas=[(str(root / "static"), "static"), (str(root / ".env.example"), ".")],
    hiddenimports=collect_submodules("app.ai_providers") + collect_submodules("uvicorn"),
    module_collection_mode={"app.ai_providers": "pyz+py"},
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [("X utf8", None, "OPTION")],
    exclude_binaries=True, name="MontageBoard",
    console=False, upx=False,
)
app = COLLECT(exe, a.binaries, a.datas, name="MontageBoard", upx=False)
