from fastapi import APIRouter, Request
from sqlalchemy import select

from ..models import BankAccount, BankTx, Document, Expense
from ..services import bank, core, invoices
from ..util import UserError
from ..web import DB, CurrentUser, Form, get_or_error, go, render, text, to_int
from .expenses import _link

router = APIRouter()


@router.get("/bank")
def index(request: Request, s: DB, user: CurrentUser, status: str = "offen"):
    txs = list(s.scalars(select(BankTx).where(BankTx.status == status).order_by(BankTx.day.desc(), BankTx.id.desc()).limit(200)))
    docs = [d for d in s.scalars(select(Document).where(Document.kind.in_(("rechnung", "storno")), Document.status == "offen")) if d.open_cents]
    exps = list(s.scalars(select(Expense).where(Expense.status == "gebucht", Expense.paid_date.is_(None))))
    return render(request, s, "bank.html", status=status, accounts=list(s.scalars(select(BankAccount))),
                  rows=[(t, bank.suggest(t, docs, exps) if status == "offen" else []) for t in txs], docs=docs)


@router.post("/bank/import")
def import_file(s: DB, user: CurrentUser, form: Form):
    f = form.get("file")
    if not hasattr(f, "file") or not f.filename:
        raise UserError("Bitte eine Datei auswählen.")
    if text(form, "account_id"):
        acc = get_or_error(s, BankAccount, to_int(text(form, "account_id")))
    else:
        acc = BankAccount(name=text(form, "account_name", 80) or "Geschäftskonto")
        s.add(acc)
        s.flush()
    new, old = bank.store(s, acc.id, bank.parse(f.file.read(20_000_000)))
    core.audit(s, user.name, "importiert", "bank", acc.name, neu=new, bekannt=old)
    return go("/bank", f"{new} neue Umsätze, {old} waren schon da")


@router.post("/bank/{id_}/zuordnen")
def assign(s: DB, user: CurrentUser, form: Form, id_: int):
    tx, target = get_or_error(s, BankTx, id_), text(form, "target")
    if tx.status == "zugeordnet":
        raise UserError("Der Bankumsatz ist schon zugeordnet.")
    kind, _, oid = target.partition(":")
    if kind == "doc":
        p = invoices.pay(s, get_or_error(s, Document, to_int(oid)), user.name, tx.day, tx.amount_cents, "Bank")
        s.flush()
        tx.payment_id, tx.status = p.id, "zugeordnet"
    elif kind == "exp":
        _link(s, tx, get_or_error(s, Expense, to_int(oid)), user.name)
    elif kind == "ignore":
        tx.status = "ignoriert"
        core.audit(s, user.name, "als privat markiert", "bank", tx.id)
    else:
        raise UserError("Bitte eine Rechnung oder einen Beleg auswählen.")
    return go("/bank", "Als privat markiert" if kind == "ignore" else "Zugeordnet")


@router.post("/bank/{id_}/loesen")
def release(s: DB, user: CurrentUser, form: Form, id_: int):
    tx = get_or_error(s, BankTx, id_)
    if tx.payment:
        invoices.void_payment(s, tx.payment, user.name)
    if tx.expense:
        core.check_open(s, tx.expense.paid_date)
        core.audit(s, user.name, "Bankzuordnung gelöst", "beleg", tx.expense.number)
        tx.expense.paid_date = None
        tx.expense_id = None
    tx.status = "offen"
    return go("/bank", "Zuordnung gelöst")
