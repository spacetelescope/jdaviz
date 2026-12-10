import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()

import os

if sys.platform.startswith("linux"):
    if getattr(sys, "frozen", False):
        # GPU rendering is disabled by default in the frozen app on Linux, 
        # because the bundled libstdc++ can lack symbols required by newer system 
        # graphics drivers.
        os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")

from pathlib import Path

from qtpy import QtCore
from qtpy.QtGui import QPixmap, QFont
from qtpy.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget


_STARTUP_APP = None
_STARTUP_SPLASH = None


def _show_early_splash():
    global _STARTUP_APP, _STARTUP_SPLASH
    _STARTUP_APP = QApplication.instance() or QApplication([])
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        source_root = Path(sys._MEIPASS)
    else:
        source_root = Path(__file__).resolve().parent.parent
    pixmap = QPixmap(str(source_root / "jdaviz/data/icons/jdaviz_logo.png"))

    _STARTUP_SPLASH = QWidget()
    _STARTUP_SPLASH.setObjectName("jdavizStartupSplash")
    _STARTUP_SPLASH.setWindowFlags(QtCore.Qt.WindowStaysOnTopHint |
                                   QtCore.Qt.FramelessWindowHint)
    _STARTUP_SPLASH.setWindowTitle("Initializing Jdaviz")

    layout = QVBoxLayout(_STARTUP_SPLASH)
    logo = QLabel()

    logo.setAlignment(QtCore.Qt.AlignCenter)
    logo.setPixmap(pixmap.scaled(320, 320, QtCore.Qt.KeepAspectRatio,
                                 QtCore.Qt.SmoothTransformation))
    _STARTUP_SPLASH.setStyleSheet("background-color: white")

    message = QLabel("Initializing Jdaviz")
    font = message.font()
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.)
    message.setStyleSheet("color: black; font-size: 20pt;font-weight:400;")
    message.setFont(font)

    message.setAlignment(QtCore.Qt.AlignCenter)

    message2 = QLabel("(JAY-dee-A-viz)")
    font = message2.font()
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, .9)
    message2.setStyleSheet("color: black; font-size: 14pt;font-weight:500;")
    message2.setFont(font)
    message2.setAlignment(QtCore.Qt.AlignCenter)

    layout.addWidget(message)
    layout.addWidget(message2)
    layout.addWidget(logo)
    _STARTUP_SPLASH.adjustSize()
    screen = _STARTUP_APP.primaryScreen()
    if screen is not None:
        splash_geometry = _STARTUP_SPLASH.frameGeometry()
        splash_geometry.moveCenter(screen.availableGeometry().center())
        _STARTUP_SPLASH.move(splash_geometry.topLeft())

    _STARTUP_SPLASH.setFixedSize(400, 400)
    _STARTUP_SPLASH.show()
    _STARTUP_APP.processEvents()


def _should_show_startup_splash(args):
    browser = None
    for index, arg in enumerate(args):
        if arg == "--browser":
            browser = args[index + 1] if index + 1 < len(args) else None
        elif arg.startswith("--browser="):
            browser = arg.split("=", 1)[1]
    return browser in (None, "qt")


if __name__ == "__main__":

    if sys.platform.startswith("win"):
        # outputs are silently discrarded instead of raising an error when the 
        # console is not available (e.g., when running as a frozen app)
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        if sys.stdin is None:
            sys.stdin = open(os.devnull, "r", encoding="utf-8")

    if _should_show_startup_splash(sys.argv[1:]):
        _show_early_splash()

    # This avoids a backend error when the CLI imports pyplot. Importing the
    # backend here also makes PyInstaller include and register it.
    import matplotlib_inline
    import matplotlib_inline.backend_inline

    # PyInstaller recommends explicitly selecting the inline backend.
    import matplotlib
    matplotlib.use("module://matplotlib_inline.backend_inline")
    # Since matplotlib 3.9, this backend is aliased to "inline".
    matplotlib.use("inline")

    # Delay importing the CLI until after the splash is visible.
    import jdaviz.cli

    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):

        # Define a safe user-writable path (e.g., user's home folder)
        user_home = Path.home()

        # create jdaviz_cache directory to save downloaded files
        jdaviz_cache = user_home / ".cache" / "jdaviz"
        jdaviz_cache.mkdir(exist_ok=True)
        os.environ['JDAVIZ_CACHE_DIR'] = str(jdaviz_cache)

        # create astropy_cache directory to save downloaded files
        # (backup in case it had been deleted or astropy not installed)
        astropy_cache = user_home / ".cache" / "astropy"
        astropy_cache.mkdir(exist_ok=True)
        os.environ['ASTROPY_CACHE_DIR'] = str(astropy_cache)

        # Change Python's working directory to a writable directory
        # This prevents Jdaviz from defaulting download_uri_to_path to the read-only _MEIPASS path
        os.chdir(user_home)

    args = sys.argv.copy()
    if not any(arg == "--browser" or arg.startswith("--browser=") for arg in args):
        args.append("--browser")
        args.append("qt")
    if not any(arg == "--layout" or arg.startswith("--layout=") for arg in args):
        args.append("--layout")
        args.append("flexible")
    sys.argv = args
    jdaviz.cli._main()
