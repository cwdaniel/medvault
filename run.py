"""Start MedVault: database, background workers, web dashboard."""
import logging
import sys
import threading
import time
import webbrowser

import uvicorn

from medvault import gpu

gpu.limit_process_threads()   # before numpy/SimpleITK start their thread pools: share the CPU

from medvault import app as appmod, config, db, importer, jobs, removal, uploads, volume3d  # noqa: E402
from medvault.auth import home  # noqa: E402
from medvault.mychart import sync as mychart  # noqa: E402
from medvault.profiles import migrate  # noqa: E402
from medvault.records import journey, reader, watch  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")


def _https(line):
    """uvicorn's words for a browser that tries https here say nothing to anybody."""
    if str(line.msg).startswith("Invalid HTTP request"):
        line.msg = ("A browser tried https, and MedVault here only has http. After signing in to a hospital that's the page that "
                    "doesn't open: change https to http in its address.")
    return True


def _backfill_3d():
    """Label maps for CT analysed before the 3D view existed (runs once, in the background)."""
    try:
        r = volume3d.backfill()
        if r["built"] or r["needs_reanalysis"]:
            logging.info("3D labels: built %d, %d CT series need re-analysis for labels",
                         len(r["built"]), len(r["needs_reanalysis"]))
    except Exception:
        logging.exception("3D label backfill failed")


def main():
    try:
        config.check_login_settings()   # first: it must never run more open than it was set up to
    except config.SettingsError as e:
        print(f"\n  {e}\n")
        sys.exit(1)
    try:
        db.init()
    except migrate.UpgradeFailed as e:
        print(f"\n  {e}\n")
        sys.exit(1)
    try:
        removal.finish()   # files of something deleted that couldn't be removed then
    except Exception:
        logging.exception("couldn't remove deleted files")
    uploads.clean_stale()
    try:
        importer.backfill_demographics()
    except Exception:
        logging.exception("couldn't read age/sex from existing studies")
    db.rewrite()     # text left in the file by what was deleted before, while nobody has to wait for it yet
    threading.Thread(target=_backfill_3d, daemon=True, name="3d-backfill").start()
    jobs.start()
    reader.start()
    mychart.start()
    watch.start()
    journey.start()
    everywhere = config.HOST in ("0.0.0.0", "::", "")
    url = f"http://{'127.0.0.1' if everywhere else config.HOST}:{config.PORT}"
    print(f"\n  MedVault is running at {url}\n  Data folder: {config.DATA_DIR}\n"
          f"  Close this window to stop.\n")
    if home.on():
        password = home.password()
        threading.Thread(target=lambda: print(
            "  On phones and other computers at home, open  "
            + "  or  ".join(f"http://{a}:{config.PORT}" for a in home.addresses())
            + f"\n  Password: {password}\n", flush=True), daemon=True).start()
    if config.OPEN_BROWSER:
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    logging.getLogger("uvicorn.error").addFilter(_https)
    uvicorn.run(appmod.app, host=config.HOST, port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
