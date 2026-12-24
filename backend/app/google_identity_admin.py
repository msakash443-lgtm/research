"""Review identities or apply an approved Google recovery from the deployment shell."""

import argparse
import re
from getpass import getpass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app import audit
from app.database import SessionLocal
from app.models import ExternalIdentity, User


def _reference(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value):
        raise argparse.ArgumentTypeError("use a non-sensitive operator or case ID (up to 80 characters)")
    return value


def _link(args: argparse.Namespace, subject: str) -> None:
    # Serialize with account changes, and let the unique subject constraint arbitrate concurrent links.
    with SessionLocal.begin() as db:
        user = db.get(User, args.user_id, with_for_update=True)
        if user is None or user.erased_at is not None or user.email != args.email.strip().lower():
            raise ValueError("The selected active account does not match the verified Google email.")
        identity_id = db.scalar(
            insert(ExternalIdentity)
            .values(user_id=user.id, provider="google", subject=subject)
            .on_conflict_do_nothing(constraint="uq_provider_subject")
            .returning(ExternalIdentity.id)
        )
        if identity_id is None:
            raise ValueError("That Google subject is already linked; no existing link was changed.")
        audit.record(
            db,
            actor=f"operator:{args.operator}",
            action="user.identity_linked",
            payload={"provider": "google", "user_id": str(user.id), "identity_id": str(identity_id), "case": args.case},
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("review", help="list account IDs with multiple external identities without changing them")
    link = commands.add_parser("link", help="apply a verified and approved recovery case")
    link.add_argument("--user-id", type=UUID, required=True)
    link.add_argument("--email", required=True)
    link.add_argument("--operator", type=_reference, required=True)
    link.add_argument("--case", type=_reference, required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "review":
            count = func.count(ExternalIdentity.id)
            with SessionLocal() as db:
                rows = db.execute(
                    select(ExternalIdentity.user_id, count)
                    .group_by(ExternalIdentity.user_id)
                    .having(count > 1)
                    .order_by(ExternalIdentity.user_id)
                )
                print("ACCOUNT_ID LINKED_IDENTITIES")
                for user_id, total in rows:
                    print(user_id, total)
        else:
            subject = getpass("Verified Google subject: ").strip()
            if not 1 <= len(subject) <= 255:
                parser.exit(1, "Invalid Google subject. No link was created.\n")
            _link(args, subject)
            print("Google identity linked and audited.")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Database operation failed. Check the deployment database and permissions.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
