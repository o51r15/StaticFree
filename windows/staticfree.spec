# PyInstaller spec for StaticFree.exe: one file, no console window, tray icon.
# Built by windows\build.bat, which runs PyInstaller from this folder.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("staticfree", includes=["templates/**/*", "static/**/*", "tools/*/templates/**/*", "tools/*/static/**/*"])
hidden = collect_submodules("staticfree") + collect_submodules("apscheduler") + ["pystray._win32"]

a = Analysis(["launcher.py"], pathex=[".."], datas=datas, hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="StaticFree", console=False, upx=False,
          icon=None)
