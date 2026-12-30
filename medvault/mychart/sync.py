"""The MyChart connections of each person, and the worker that fetches from them: right after connecting, once a
day from then on, and when somebody asks.

A connection's status: "signing in" (the browser is at the hospital), "asking" (it is about somebody with another
name or birth date: whose records are these?), "fetching", "done", "error", or "signed out" (the permission has
run out). Before all that a hospital can be "waiting" (it doesn't know MedVault's ID yet, which takes up to two days after
registering with Epic) and then "ready"."""
import logging
import queue
import threading
import time

import requests

from .. import db, removal
from ..profiles import store as profile_store
from ..records import attached, providers, store, watch
from . import epic, fhir

log = logging.getLogger("medvault.mychart")
DAY = 24 * 3600
READS = 1             # one more when MedVault has learned to read more of what was there all along: then everything is read once again
LOOK_S = 1800         # between two looks at a hospital somebody is waiting for
NOT_YET = "Doesn't know your MedVault yet. MedVault keeps checking and tells you."

_q = queue.Queue()
_tokens = {}        # connection -> the token of its sign-in, which isn't kept anywhere else


class _Gone(Exception):
    """The connection was removed while it was fetching."""


def start():
    """At the start of the app. It only reads: the database may be busy then, and MedVault has to start all the same."""
    for link in db.rows("SELECT id FROM mychart_links WHERE status='fetching'"):       # cut off by a restart
        _q.put(link["id"])
    threading.Thread(target=_worker, daemon=True, name="mychart-worker").start()


def _worker():
    pause = 5       # soon after the start, then every quarter of an hour
    while True:
        try:
            try:
                todo = [_q.get(timeout=pause)]
            except queue.Empty:
                pause = 900
                for link in waiting():
                    look_for(link)
                todo = due()
            for link in todo:
                fetch(link)
        except Exception:       # the database was busy for too long: the next round does it
            log.exception("couldn't look for new records")


def due(now=None):
    """The connections nobody has asked for a day. One that can't be used without signing in again isn't."""
    return [x["id"] for x in db.rows(
        "SELECT id FROM mychart_links WHERE client_id<>'' AND status IN ('done', 'error') AND tried_at<?", ((now or time.time()) - DAY,))]


# ---- hospitals that aren't ready yet ---------------------------------------------------------------

def wait_for(pid, hospital):
    """Keep an eye on a hospital that doesn't know MedVault yet. None if the person has been deleted."""
    now = time.time()
    there = db.one("SELECT id FROM mychart_links WHERE profile_id=? AND base=? AND status IN ('waiting', 'ready')", (pid, hospital["base"]))
    if there:
        db.execute("UPDATE mychart_links SET status='waiting', message=?, tried_at=? WHERE id=?", (NOT_YET, now, there["id"]))
        return there["id"]
    return db.insert_for_profile("mychart_links", {"profile_id": pid, "hospital": hospital["name"], "base": hospital["base"],
                                                   "status": "waiting", "message": NOT_YET, "created_at": now, "tried_at": now})


def start_over():
    """MedVault has another ID now: no hospital somebody waits for knows that one yet."""
    db.execute("UPDATE mychart_links SET status='waiting', message=?, created_at=?, tried_at=0 WHERE status IN ('waiting', 'ready')", (NOT_YET, time.time()))


def waiting(now=None):
    return [x["id"] for x in db.rows("SELECT id FROM mychart_links WHERE status='waiting' AND tried_at<?", ((now or time.time()) - LOOK_S,))]


def look_for(link_id):
    link = db.one("SELECT base, created_at FROM mychart_links WHERE id=? AND status='waiting'", (link_id,))
    if not link:
        return
    known, now = epic.knows(link["base"]), time.time()
    if known == "yes":
        message = "Ready. Sign in to MyChart to connect it."
    elif known == "address":
        message = f"Epic has another endpoint URI for your MedVault. It has to be exactly {epic.return_url()}"
    elif known == "no" and now - link["created_at"] > 2 * DAY:
        message = ("Still doesn't know your MedVault after two days. Check on your app's page at Epic that it is marked Ready for "
                   f"Production, and that the endpoint URI is exactly {epic.return_url()}")
    else:
        message = NOT_YET
    db.execute("UPDATE mychart_links SET status=?, message=?, tried_at=? WHERE id=? AND status='waiting'",
               ("ready" if known == "yes" else "waiting", message, now, link_id))


# ---- fetching --------------------------------------------------------------------------------------

def enqueue(link_id, token=None):
    if token:
        _tokens[link_id] = token
    db.execute("UPDATE mychart_links SET status='fetching', message='Waiting' WHERE id=?", (link_id,))
    _q.put(link_id)


def fetch(link_id):
    """Everything this connection may see (the worker's loop body); never raises."""
    def tell(message, status="fetching"):
        with db.conn() as c:
            if not c.execute("UPDATE mychart_links SET status=?, message=? WHERE id=?", (status, message, link_id)).rowcount:
                raise _Gone()
    try:
        link = db.one("SELECT * FROM mychart_links WHERE id=?", (link_id,))
        if not link:
            return
        db.execute("UPDATE mychart_links SET tried_at=? WHERE id=?", (time.time(), link_id))
        gone = set(link["deleted"].split("\n"))
        known = gone | ({r["key"] for r in db.rows("SELECT key FROM records WHERE link_id=?", (link_id,))} if link["reads"] == READS else set())
        reader = fhir.Reader(epic.Server(link, _tokens.pop(link_id, None)), link["hospital"], link["zone"], known, tell, providers.settled(link["profile_id"]),
                             attached.there(link_id))
        records = [r for r in reader.everything() if store.key_of(r) not in gone]
        today = time.strftime("%Y-%m-%d")
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM mychart_links WHERE id=?", (link_id,)).fetchone():
                raise _Gone()

            def there():        # without what is empty, and the day of the hospital's newest list, which is another one every day
                return {r[0]: r[1:] for r in c.execute("SELECT id, date, title, doctor, place, body, json_patch('{}', json_remove(data, '$.listed')) FROM records "
                                                       "WHERE profile_id=?", (link["profile_id"],))}
            before = there()
            for r in records:
                store.add(c, link["profile_id"], r, link_id=link_id, asof=today if r["kind"] in store.INFO else "")
            store.settle(c, link["profile_id"], reader.plans)
            for name, more in reader.providers.items():
                providers.keep(c, link["profile_id"], name, **more)
            now = there()
            new, changed = len(now.keys() - before.keys()), sum(now[i] != before[i] for i in now.keys() & before.keys())
            c.execute("UPDATE mychart_links SET synced_at=? WHERE id=?", (time.time(), link_id))
        files = _get_files(link, reader, gone, tell)
        db.execute("UPDATE mychart_links SET reads=? WHERE id=?", (READS, link_id))
        watch.wake()
        says = " and ".join(f"{n:,} {what}{'' if n == 1 else 's'}" for n, what in ((new, "new record"), (changed, "updated record"), (files, "new file")) if n) or "Nothing new"
        tell(says + (f". MyChart didn't share: {', '.join(reader.missed)}" if reader.missed else ""), "done")
    except _Gone:
        pass
    except epic.SignInAgain as e:
        _end(link_id, "signed out", str(e))
    except epic.Refused as e:
        _end(link_id, "error", str(e))
    except requests.RequestException as e:
        log.warning("connection %s: %s", link_id, type(e).__name__)
        _end(link_id, "error", "The hospital's server isn't answering. MedVault tries again tomorrow.")
    except Exception:
        log.exception("couldn't fetch from connection %s", link_id)
        _end(link_id, "error", "Something went wrong while reading MyChart's answers. The log on the server says what.")


def _get_files(link, reader, gone, tell):
    """The PDFs and pictures, each stored as soon as it is here: if this is cut off, the next round goes on from there. Returns how many were new."""
    todo = [f for f in reader.files if store.key_of(f["record"]) not in gone]
    new = lost = in_a_row = 0
    for n, f in enumerate(todo):
        tell(f"Getting files, {n + 1} of {len(todo)}")
        try:
            content = reader.content(f)
        except epic.SignInAgain:
            raise
        except (epic.Refused, requests.RequestException) as e:
            log.info("a file: %s", e if isinstance(e, epic.Refused) else type(e).__name__)
            lost, in_a_row = lost + 1, in_a_row + 1
            if in_a_row == 5:       # the app may not read them
                lost += len(todo) - n - 1
                break
            continue
        in_a_row = 0
        kept = attached.keep(link, f, content)
        if kept is None:
            raise _Gone()
        new += bool(kept)
    if lost:
        reader.missed.append(f"{lost} of {len(todo)} files")
    return new


def _end(link_id, status, message):
    db.execute("UPDATE mychart_links SET status=?, message=? WHERE id=?", (status, message, link_id))


# ---- connections ---------------------------------------------------------------------------------

def listed(pid):
    """What the page may know: nothing that opens anything."""
    return [{**x, "lasting": bool(x["lasting"])} for x in db.rows(
        "SELECT id, hospital, base, patient_name, status, message, synced_at, tried_at, client_id<>'' AS lasting FROM mychart_links "
        "WHERE profile_id=? AND status<>'signing in' ORDER BY id", (pid,))]


def begin(pid, hospital, zone, state, verifier, token_url):
    """None if the person has been deleted."""
    db.execute("DELETE FROM mychart_links WHERE status='signing in' AND created_at<?", (time.time() - 3600,))
    return db.insert_for_profile("mychart_links", {
        "profile_id": pid, "hospital": hospital["name"], "base": hospital["base"], "token_url": token_url, "zone": zone,
        "state": state, "verifier": verifier, "status": "signing in", "message": "", "created_at": time.time(), "tried_at": 0})


def finish(state, code):
    """The browser is back from the hospital. (connection, a question if it is about somebody else)"""
    with db.conn() as c:        # a code works once, and so does this
        c.execute("BEGIN IMMEDIATE")
        c.row_factory = _dict
        link = c.execute("SELECT * FROM mychart_links WHERE state=? AND status='signing in' AND created_at>?",
                         (state, time.time() - 3600)).fetchone()
        if link:
            c.execute("UPDATE mychart_links SET state=NULL WHERE id=?", (link["id"],))
    if not link:
        raise epic.Refused("That sign-in has expired. Connect again.")
    try:
        token = epic.trade(link["token_url"], link["base"], code, link["verifier"])
        own = epic.register(link["token_url"], link["base"], token["access_token"])
        link.update(patient=token["patient"], client_id=own[0] if own else "", private_key=own[1] if own else "")
        server = epic.Server(link, None if own else token)      # registering uses the first token up
        name, birth = fhir.person(server)
    except BaseException:
        db.execute("DELETE FROM mychart_links WHERE id=?", (link["id"],))
        raise
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        # connected again: the same connection with a new key
        old = c.execute("SELECT id FROM mychart_links WHERE profile_id=? AND base=? AND patient=? AND status NOT IN ('signing in', 'asking')",
                        (link["profile_id"], link["base"], link["patient"])).fetchone()
        if old:
            c.execute("DELETE FROM mychart_links WHERE id=?", (link["id"],))
            link["id"] = old[0]
        question = None if old else profile_store.somebody_else(link["profile_id"], name, birth)
        done = c.execute("UPDATE mychart_links SET patient=?, patient_name=?, birth=?, client_id=?, private_key=?, zone=?, state=NULL, verifier=NULL, "
                         "status='asking', message=? WHERE id=?",
                         (link["patient"], name, birth, link["client_id"], link["private_key"], link["zone"], question or "", link["id"])).rowcount
        c.execute("DELETE FROM mychart_links WHERE profile_id=? AND base=? AND status IN ('waiting', 'ready')", (link["profile_id"], link["base"]))
    if not done:
        raise epic.Refused("This connection was removed in the meantime")
    keep = {"access_token": server.token, "expires_in": int(server.until - time.time()) + 60}
    if question:
        _tokens[link["id"]] = keep
    else:
        confirm(link["id"], keep)
    return link, question


def _dict(cursor, row):
    return {d[0]: v for d, v in zip(cursor.description, row)}


def confirm(link_id, token=None):
    """These are the open person's records: fetch them."""
    link = db.one("SELECT profile_id, birth FROM mychart_links WHERE id=?", (link_id,))
    if link and link["birth"] and len(link["birth"]) == 10:
        profile_store.fill_in_birth_date(link["profile_id"], link["birth"])
    enqueue(link_id, token)


def remove(link_id, records):
    """Forget the connection and its key; `records`: and everything that came from it."""
    _tokens.pop(link_id, None)
    with removal.delete() as (c, files):
        whose = c.execute("SELECT profile_id FROM mychart_links WHERE id=?", (link_id,)).fetchone()
        c.execute("DELETE FROM records WHERE link_id=?" if records else "UPDATE records SET link_id=NULL WHERE link_id=?", (link_id,))
        if records and whose:
            providers.tidy(c, whose[0])
            files += store.left_over(c)
        c.execute("DELETE FROM mychart_links WHERE id=?", (link_id,))
    db.rewrite()        # so the key isn't left in the database file
