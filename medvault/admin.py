"""For whoever runs the server, when a login is lost or the wrong one signed in first:

  python -m medvault.admin list
  python -m medvault.admin give "Emma" anna     Emma's records now belong to the login anna
  python -m medvault.admin owner anna           anna is the server's owner

With Docker: docker compose exec app python -m medvault.admin list"""
import sys
import time

from . import config, db
from .profiles import store


def _login(c, username):
    """The newest one called that: after Keycloak was set up anew, everybody has a second one."""
    row = c.execute("SELECT id FROM logins WHERE username=? ORDER BY last_seen DESC, id DESC",
                    (store.tidy(username),)).fetchone()
    if not row:
        raise SystemExit(f"Nobody called {username} has signed in to MedVault yet. They have to do that once first.")
    return row[0]


def show(c):
    print("Logins:")
    for r in c.execute("SELECT * FROM logins ORDER BY id"):
        print(f"  {r['username']}{'  (server owner)' if r['is_owner'] else ''}")
    print("People:")
    for r in c.execute("SELECT p.id, p.name, l.username FROM profiles p LEFT JOIN logins l "
                       "ON l.id = p.creator_login_id ORDER BY p.id"):
        print(f"  {r['id']}  {r['name']}  belongs to {r['username'] or 'nobody'}")


def give(c, who, username):
    people = c.execute("SELECT id, name FROM profiles WHERE name=? OR id=?",
                       (who, int(who) if who.isdigit() else None)).fetchall()
    if len(people) != 1:
        raise SystemExit(f"There is {'nobody' if not people else 'more than one person'} called {who}. "
                         "Use the number from: python -m medvault.admin list")
    pid, name = people[0]
    login = _login(c, username)
    c.execute("DELETE FROM profile_shares WHERE profile_id=? AND login_id=?", (pid, login))
    c.execute("UPDATE profiles SET creator_login_id=?, reassigned_at=? WHERE id=?", (login, time.time(), pid))
    print(f"{name} belongs to {username} now.")


def owner(c, username):
    login = _login(c, username)
    c.execute("UPDATE logins SET is_owner=(id=?)", (login,))
    print(f"{username} is the server's owner now.")


COMMANDS = {("list", 0): show, ("give", 2): give, ("owner", 1): owner}


def main(args):
    command = COMMANDS.get((args[0], len(args) - 1)) if args else None
    if not command:
        raise SystemExit(__doc__)
    if not config.DB_PATH.exists():
        raise SystemExit(f"There is no MedVault database at {config.DB_PATH}")
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        command(c, *args[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
