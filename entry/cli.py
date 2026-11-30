"""The terminal for named people. Run: python -m entry.cli --help"""

import argparse
import getpass
import json
import sys

from app.wiring import ROOT, App
from core import planner, quotes, readable, report, risk
from core.auth import AuthError
from core.decisions import Denied
from core.ledger import LedgerError


def show(value) -> None:
    # ASCII escaping stops text from a vendor or model repainting the screen.
    print(json.dumps(value, indent=2, ensure_ascii=True))


def hidden_prompt(label: str) -> str:
    if not sys.stdin.isatty():
        raise Denied("A passphrase can only be typed at an interactive terminal")
    return getpass.getpass(label)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="amber")
    top.add_argument("--data", default=str(ROOT / "run"), help="folder for the databases")
    sub = top.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="load the sample project")
    sub.add_parser("enrol", help="set a person's passphrase").add_argument("name")
    job = sub.add_parser("create-job")
    job.add_argument("job_id")
    job.add_argument("goal")
    job.add_argument("--budget", help="for example 450000 USD", nargs=2)
    job.add_argument("--order-by")
    order = sub.add_parser("propose-order", help="core builds the order from a quote")
    order.add_argument("job_id")
    order.add_argument("quote_id")
    cmd = sub.add_parser("retry-job", help="plan a stuck job again")
    cmd.add_argument("job_id")
    cmd.add_argument("name")
    sub.add_parser("pending", help="what needs a person")
    cmd = sub.add_parser("log")
    cmd.add_argument("job_id", nargs="?")
    cmd.add_argument("--readable", metavar="FILE",
                     help="write a plain Markdown log of the job to FILE")
    sub.add_parser("advance").add_argument("--days", type=int, default=0)

    for name in ("approve", "reject", "reopen"):
        cmd = sub.add_parser(name)
        cmd.add_argument("key")
        cmd.add_argument("name")
    cmd = sub.add_parser("resolve", help="settle an unknown outcome")
    cmd.add_argument("key")
    cmd.add_argument("name")
    group = cmd.add_mutually_exclusive_group(required=True)
    group.add_argument("--happened", action="store_true")
    group.add_argument("--did-not-happen", action="store_true")
    cmd.add_argument("--evidence", required=True)
    cmd.add_argument("--receipt")
    cmd = sub.add_parser("accept-quote")
    cmd.add_argument("ref", type=int)
    cmd.add_argument("name")
    for command, target in (("dismiss-quote", "ref"), ("dismiss-event", "seq")):
        cmd = sub.add_parser(command)
        cmd.add_argument(target, type=int)
        cmd.add_argument("name")
        cmd.add_argument("--reason", required=True)
    return top


def run(app: App, args, ask) -> None:
    decisions, ledger = app.decisions, app.ledger
    c = args.command
    if c == "init":
        print("Project loaded" if app.load_project() else "Already loaded")
    elif c == "enrol":
        first = ask(f"New passphrase for {args.name}: ")
        if ask("Type it again: ") != first:
            raise AuthError("The two entries differ")
        app.auth.enrol(args.name, first)
        print("Enrolled")
    elif c == "create-job":
        limits = {}
        if args.budget:
            limits["budget"] = {"amount": args.budget[0], "currency": args.budget[1]}
        if args.order_by:
            limits["order_by"] = args.order_by
        app.store.create_job(args.job_id, args.goal, limits)
        print("Job created")
    elif c == "propose-order":
        show(ledger.propose(args.job_id, "place_order",
                            quotes.build_order(app.store, args.quote_id)))
    elif c == "pending":
        show({
            "actions": ledger.with_status("proposed", "approved", "unknown", "failed",
                                          "verification_failed"),
            "received_quotes": quotes.rows(app.store, "received"),
            "failed_events": app.store.events_with_status("failed"),
        })
    elif c == "log":
        if args.readable:
            if not args.job_id:
                raise ValueError("Name the job for a readable log")
            with open(args.readable, "w", encoding="utf-8") as handle:
                handle.write(readable.render(ledger, args.job_id))
            print(f"Written to {args.readable}")
        else:
            show(app.store.audit_log(args.job_id))
    elif c == "advance":
        show(app.advance(args.days, app.model()))
    elif c in ("approve", "reject"):
        action = ledger.get(args.key)
        print(f"You are about to {c.upper()} this action:")
        show({k: action[k] for k in ("key", "job_id", "kind", "payload")})
        waiting = {w["key"]: w for w in report.pending(ledger, action["job_id"])}
        reason = waiting.get(action["key"], {})
        show({"job_goal": planner.goal_of(app.store, action["job_id"]),
              "RISK": risk.level(action["kind"]), "why_proposed": reason.get("why"), "goal_words": reason.get("asked_by"),
              "emails_or_actions_from_this_step": reason.get("batch_size"),
              "job_constraints": app.store.constraints(action["job_id"])})
        # The hash of what was just shown, taken before the passphrase prompt.
        getattr(decisions, c)(args.name, ask("Passphrase: "), args.key,
                              action["content_hash"])
        print("Saved. Nothing runs until 'advance'.")
    elif c == "retry-job":
        decisions.retry_job(args.name, ask("Passphrase: "), args.job_id)
        print("Saved. The next advance will plan it again.")
    elif c == "reopen":
        decisions.reopen_failed(args.name, ask("Passphrase: "), args.key)
    elif c == "resolve":
        show(ledger.get(args.key))
        decisions.resolve_unknown(args.name, ask("Passphrase: "), args.key,
                                  args.happened, args.evidence, args.receipt)
    elif c in ("accept-quote", "dismiss-quote"):
        row = quotes.get(app.store, args.ref)
        show(row)
        if c == "accept-quote":
            print("A matching email does not prove a quote is genuine. If anything is "
                  "unusual, confirm it with the vendor through a known contact.")
            decisions.accept_quote(args.name, ask("Passphrase: "), args.ref,
                                   row["content_hash"])
        else:
            decisions.dismiss_quote(args.name, ask("Passphrase: "), args.ref,
                                    row["content_hash"], args.reason)
        print("Saved")
    elif c == "dismiss-event":
        show(app.store.event(args.seq))
        decisions.dismiss_event(args.name, ask("Passphrase: "), args.seq, args.reason)
        print("Saved")


def main(argv=None, ask=hidden_prompt, app_factory=App) -> int:
    args = parser().parse_args(argv)
    app = app_factory(args.data)
    try:
        run(app, args, ask)
        return 0
    except (Denied, AuthError, LedgerError, quotes.QuoteError, ValueError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    finally:
        app.close()


if __name__ == "__main__":
    raise SystemExit(main())
