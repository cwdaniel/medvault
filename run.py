"""Start MedVault: database, background workers, CD watcher, web dashboard."""
import logging
import threading
import time
import webbrowser

import uvicorn

from medvault import app as appmod, cdwatch, config, db, importer, jobs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")


def main():
    db.init()
    try:
        importer.backfill_demographics()
    except Exception:
        logging.exception("couldn't read age/sex from existing studies")
    jobs.start()
    if config.WATCH_DRIVES:
        w = cdwatch.DriveWatcher(on_new_media=lambda root, label: jobs.enqueue_import(root, label))
        w.start()
        appmod.watcher = w
    url = f"http://{config.HOST}:{config.PORT}"
    print(f"\n  MedVault is running at {url}\n  Data folder: {config.DATA_DIR}\n"
          f"  Close this window to stop.\n")
    threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    uvicorn.run(appmod.app, host=config.HOST, port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
