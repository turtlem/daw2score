"""Application name, data folder and settings (Riffdesk, formerly daw2score).

The first run after the rename copies the old data folder (recent projects, written scores, user drum
maps, caches) and the old Qt settings to the new names; the old ones are left in place.
"""
import os, shutil, sys

NAME = "Riffdesk"
OLD_NAME = "daw2score"


def _data_dir(name):
    if sys.platform == "darwin":
        return os.path.expanduser(f"~/Library/Application Support/{name}")
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), name)


APP_DIR = _data_dir(NAME)
OLD_APP_DIR = _data_dir(OLD_NAME)


def migrate_dir():
    """Copy the daw2score data folder to the Riffdesk one when only the old one exists."""
    if os.path.isdir(APP_DIR) or not os.path.isdir(OLD_APP_DIR):
        return False
    try:
        shutil.copytree(OLD_APP_DIR, APP_DIR, ignore=shutil.ignore_patterns("numba_cache", "*.log", "*.log.old"))
        return True
    except OSError:
        return False


def settings():
    """The Qt settings of the app; the daw2score ones are copied over on first use."""
    from PySide6.QtCore import QSettings
    test = os.environ.get("RIFFDESK_SETTINGS")  # headless tests: a throwaway .ini, no migration
    if test:
        return QSettings(test, QSettings.IniFormat)
    qs = QSettings(NAME, NAME)
    if not qs.value("migrated"):
        old = QSettings(OLD_NAME, OLD_NAME)
        for k in old.allKeys():
            if not qs.contains(k):
                qs.setValue(k, old.value(k))
        qs.setValue("migrated", 1)
    return qs
