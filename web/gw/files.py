"""sys.files на ПК — настоящий список файлов каталога страниц (gw.root).

Это функция файловой системы шлюза, а не прибора: ответ по форме
main/apih_files.c (handle_files) — STA, TOTAL, USED, PATH, PARENT, FILES —
чтобы главная страница на ПК показывала настоящие страницы.

    gw.route("sys.files", sys_files)        # маршрут позже fuzz — главнее
"""
SYS_OK, SYS_BAD_ARG = "0x00000000", "0x80000003"
FS_TOTAL = 2_162_688                        # раздел LittleFS прибора


def sanitize(path):
    """Как fs_path_sanitize: абсолютный путь, слэши схлопнуты; «.» и «..» — отказ (None)."""
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    segs = [s for s in path.split("/") if s]
    if any(s in (".", "..") for s in segs):
        return None
    return "/" + "/".join(segs)


def listing(root, requested):
    path = sanitize(requested or "/")
    out = {"STA": SYS_OK, "TOTAL": FS_TOTAL, "USED": 0}
    if path is None:
        return {**out, "ERR": "PATH", "STA": SYS_BAD_ARG}
    out["PATH"] = path
    if path != "/":
        out["PARENT"] = path.rsplit("/", 1)[0] or "/"
    d = root / path.lstrip("/")
    if not d.is_dir():
        return {**out, "FILES": [], "ERR": "FS", "STA": SYS_BAD_ARG}
    out["FILES"] = [{"NAME": e.name, "SIZE": 0 if e.is_dir() else e.stat().st_size, "DIR": e.is_dir()}
                    for e in sorted(d.iterdir()) if not e.name.startswith(".")]
    return out


async def sys_files(gw, req):
    requested = req.arg.get("PATH") if isinstance(req.arg, dict) else None
    await req.respond(listing(gw.root, requested))
