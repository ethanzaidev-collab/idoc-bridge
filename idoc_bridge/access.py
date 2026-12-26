"""Who may do what. Tokens are kept as hashes; every token has a name, which is what the audit trail shows."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from hashlib import sha256

from .store import Store

# What each role may do. A role has exactly these rights: an operator cannot send in IDocs, an ERP cannot replay.
RIGHTS: dict[str, frozenset[str]] = {
    "erp": frozenset({"send idocs"}),
    "warehouse": frozenset({"send events"}),
    "viewer": frozenset({"look"}),
    "operator": frozenset({"look", "change"}),
}


@dataclass(frozen=True)
class Caller:
    name: str
    role: str
    partner: str  # for an ERP: the partner number it may send for

    def may(self, right: str) -> bool:
        return right in RIGHTS[self.role]


def digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def issue(store: Store, name: str, role: str, partner: str = "", token: str = "", by: str = "command line") -> str:
    """Creates a token and returns it. It cannot be shown again."""
    if role not in RIGHTS:
        raise ValueError(f"role must be one of {', '.join(RIGHTS)}")
    if (role == "erp") != bool(partner):
        raise ValueError("a token for an ERP needs its partner number, and only that one has any")
    token = token or secrets.token_urlsafe(32)
    with store.write("token issued") as tx:
        if tx.row("SELECT 1 FROM tokens WHERE name = ?", name):
            raise ValueError(f"there is already a token called {name}")
        tx.insert("tokens", hash=digest(token), name=name, role=role, partner=partner, created_at=tx.now())
        tx.audit(by, "issue token", name, None, {"role": role, "partner": partner}, "")
    return token


def revoke(store: Store, name: str, by: str = "command line") -> None:
    with store.write("token revoked") as tx:
        changed = tx.run("UPDATE tokens SET revoked_at = ? WHERE name = ? AND revoked_at IS NULL", tx.now(), name)
        if not changed.rowcount:
            raise ValueError(f"there is no valid token called {name}")
        tx.audit(by, "revoke token", name, None, None, "")


def caller(store: Store, token: str) -> Caller | None:
    with store.read() as db:
        row = db.row("SELECT name, role, partner FROM tokens WHERE hash = ? AND revoked_at IS NULL", digest(token))
    return Caller(row["name"], row["role"], row["partner"]) if row else None
