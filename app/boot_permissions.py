"""
Liest die Benutzer-Einstellungen (PUID/PGID/UMASK) für entrypoint.sh aus der config.yaml.

Läuft beim Containerstart als root, BEVOR AniLoader selbst startet – deshalb
bewusst eigenständig (nur PyYAML, kein Import aus dem app-Paket, das sonst
schon Log-Dateien als root anlegen könnte).

Ausgabe: Shell-Zuweisungen für ``eval``, z.B.::

    CFG_PUID=1000
    CFG_PGID=1000
    CFG_UMASK=022
    CFG_FIX_PERMISSIONS=true

Ein gesetzter Merker ``permissions.fix_on_next_start`` (Knopf „Jetzt anwenden“
in der Web-UI) wird dabei zurückgesetzt, damit die Medienordner nur einmal
rekursiv übernommen werden.
"""

import os
import re
import shlex
import sys


def _clean_id(value):
    if value is None or isinstance(value, bool):
        return ""
    value = str(value).strip()
    return value if re.fullmatch(r"\d{1,5}", value) and int(value) <= 65535 else ""


def _clean_umask(value):
    value = str(value if value is not None else "").strip()
    return value if re.fullmatch(r"0?[0-7]{3}", value) else ""


def main(path: str) -> int:
    try:
        import yaml
    except ImportError:
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return 0
    if not isinstance(cfg, dict):
        return 0
    perm = cfg.get("permissions") or {}
    if not isinstance(perm, dict):
        return 0

    fix = bool(perm.get("fix_on_next_start"))
    print(f"CFG_PUID={_clean_id(perm.get('puid'))}")
    print(f"CFG_PGID={_clean_id(perm.get('pgid'))}")
    print(f"CFG_UMASK={_clean_umask(perm.get('umask'))}")
    print(f"CFG_FIX_PERMISSIONS={'true' if fix else 'false'}")

    # Konfigurierte Medienordner (z.B. eigene Mounts im separate-Modus),
    # zeilenweise – entrypoint.sh nimmt sie zusätzlich zu den Standardordnern.
    storage = cfg.get("storage") or {}
    dirs = []
    if isinstance(storage, dict):
        for key in ("download_path", "anime_path", "series_path", "anime_movies_path", "serien_movies_path"):
            value = storage.get(key)
            if isinstance(value, str) and value.startswith("/") and "\n" not in value:
                dirs.append(value)
    print(f"CFG_MEDIA_DIRS={shlex.quote(chr(10).join(dirs))}")

    if fix:
        perm["fix_on_next_start"] = False
        cfg["permissions"] = perm
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                yaml.safe_dump(cfg, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
            os.replace(tmp, path)
        except OSError as e:
            print(f"Merker fix_on_next_start nicht zurückgesetzt: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/app/data/config.yaml"))
