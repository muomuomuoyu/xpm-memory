"""Explicit local operator authorization, not an OS-level security boundary.

The operator enrolls a passphrase in an interactive terminal. The ordinary agent
CLI never needs it. A same-privilege process can still change local files/SQLite;
this mechanism is for preventing accidental self-approval in the normal API.
"""
import getpass
import hashlib
import hmac
import os
import sys

from .storage import Error, now, transaction

_ROUNDS = 240_000


def setup_operator_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS operator_authority (
        project_id TEXT PRIMARY KEY, salt TEXT NOT NULL, verifier TEXT NOT NULL,
        rounds INTEGER NOT NULL, created_at TEXT NOT NULL)""")


def _derive(secret, salt, rounds):
    if not isinstance(secret, str) or not secret:
        raise Error("Operator authorization is required")
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), bytes.fromhex(salt), rounds).hex()


def enroll_operator(memory, passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        raise Error("Operator passphrase must contain at least 12 characters")
    setup_operator_table(memory.state)
    project = memory.config["project_id"]
    salt = os.urandom(24).hex()
    verifier = _derive(passphrase, salt, _ROUNDS)
    with transaction(memory.state):
        if memory.state.execute("SELECT 1 FROM operator_authority WHERE project_id=?", (project,)).fetchone():
            raise Error("Operator already enrolled; do not overwrite the existing authority")
        memory.state.execute("INSERT INTO operator_authority VALUES(?,?,?,?,?)",
                             (project, salt, verifier, _ROUNDS, now()))
    return {"operator_enrolled": True, "project_id": project}


def require_operator(memory, passphrase):
    setup_operator_table(memory.state)
    row = memory.state.execute("SELECT * FROM operator_authority WHERE project_id=?",
                               (memory.config["project_id"],)).fetchone()
    if row is None:
        raise Error("No operator enrolled. A human must run xpm operator init in a trusted terminal")
    if not hmac.compare_digest(_derive(passphrase, row["salt"], row["rounds"]), row["verifier"]):
        raise Error("Operator authorization failed")


def prompt_passphrase(*, enrollment=False):
    # Never accept secrets in command arguments, configuration, or redirected stdin.
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise Error("Operator commands require a human-controlled interactive terminal")
    secret = getpass.getpass("XPM operator passphrase: ")
    if enrollment:
        repeated = getpass.getpass("Repeat passphrase: ")
        if not hmac.compare_digest(secret.encode("utf-8"), repeated.encode("utf-8")):
            raise Error("Passphrases do not match")
    return secret
