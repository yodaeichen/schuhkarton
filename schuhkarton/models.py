from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def pk():
    return mapped_column(primary_key=True, autoincrement=True)


class Setting(Base):
    __tablename__ = "setting"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Counter(Base):
    """Letzte vergebene Nummer je Nummernkreis und Jahr."""
    __tablename__ = "counter"
    kind: Mapped[str] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(primary_key=True)
    last: Mapped[int] = mapped_column(default=0)


class User(Base):
    __tablename__ = "user"
    id: Mapped[int] = pk()
    name: Mapped[str]
    email: Mapped[str] = mapped_column(unique=True)
    password: Mapped[str]
    role: Mapped[str] = mapped_column(default="bearbeiten")  # admin, bearbeiten, lesen
    active: Mapped[bool] = mapped_column(default=True)
    look: Mapped[str] = mapped_column(Text, default="", server_default="")  # Farbschema, leer = Vorgabe
    totp_secret: Mapped[str] = mapped_column(default="", server_default="")    # Authenticator-App eingerichtet
    totp_pending: Mapped[str] = mapped_column(default="", server_default="")   # Einrichtung noch nicht bestätigt
    totp_last: Mapped[int] = mapped_column(default=0, server_default="0")      # zuletzt benutzter Zeitschritt
    mail_2fa: Mapped[bool] = mapped_column(default=False, server_default="0")
    recovery_json: Mapped[str] = mapped_column(Text, default="", server_default="")

    @property
    def has_2fa(self) -> bool:
        return bool(self.totp_secret or self.mail_2fa)


class Challenge(Base):
    """Begonnene Anmeldung oder Einrichtung, die noch auf den zweiten Faktor wartet."""
    __tablename__ = "challenge"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    purpose: Mapped[str]  # anmelden, einrichten
    code_hash: Mapped[str] = mapped_column(default="")
    sent_at: Mapped[datetime | None]
    expires: Mapped[datetime]
    user: Mapped[User] = relationship()


class TrustedDevice(Base):
    __tablename__ = "trusted_device"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    expires: Mapped[datetime]


class LoginSession(Base):
    __tablename__ = "login_session"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    csrf: Mapped[str]
    expires: Mapped[datetime]
    user: Mapped[User] = relationship()


class Contact(Base):
    __tablename__ = "contact"
    id: Mapped[int] = pk()
    number: Mapped[str] = mapped_column(default="")
    kind: Mapped[str] = mapped_column(default="kunde")  # kunde, lieferant, beides
    company: Mapped[str] = mapped_column(default="")
    first_name: Mapped[str] = mapped_column(default="")
    last_name: Mapped[str] = mapped_column(default="")
    street: Mapped[str] = mapped_column(default="")
    zip: Mapped[str] = mapped_column(default="")
    city: Mapped[str] = mapped_column(default="")
    country: Mapped[str] = mapped_column(default="DE")
    email: Mapped[str] = mapped_column(default="")
    phone: Mapped[str] = mapped_column(default="")
    vat_id: Mapped[str] = mapped_column(default="")
    buyer_ref: Mapped[str] = mapped_column(default="")  # Leitweg-ID / Kundenreferenz
    payment_days: Mapped[int | None]
    note: Mapped[str] = mapped_column(Text, default="")
    archived: Mapped[bool] = mapped_column(default=False)

    @property
    def person(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def name(self) -> str:
        return self.company or self.person


class Article(Base):
    __tablename__ = "article"
    id: Mapped[int] = pk()
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(default="Stk")
    price_cents: Mapped[int] = mapped_column(default=0)
    archived: Mapped[bool] = mapped_column(default=False)


class Project(Base):
    __tablename__ = "project"
    id: Mapped[int] = pk()
    contact_id: Mapped[int] = mapped_column(ForeignKey("contact.id"))
    name: Mapped[str]
    hourly_cents: Mapped[int] = mapped_column(default=0)
    budget_minutes: Mapped[int] = mapped_column(default=0)
    done: Mapped[bool] = mapped_column(default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    contact: Mapped[Contact] = relationship()
    times: Mapped[list["TimeEntry"]] = relationship(
        back_populates="project", order_by="desc(TimeEntry.day), desc(TimeEntry.id)")


class TimeEntry(Base):
    __tablename__ = "time_entry"
    id: Mapped[int] = pk()
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    day: Mapped[date]
    minutes: Mapped[int] = mapped_column(default=0)
    text: Mapped[str] = mapped_column(Text, default="")
    billable: Mapped[bool] = mapped_column(default=True)
    started_at: Mapped[datetime | None]  # gesetzt = Stoppuhr läuft
    document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id"))
    project: Mapped[Project] = relationship(back_populates="times")
    user: Mapped[User] = relationship()


class Form(Base):
    """Aufbau eines Formulars. key = angebot, rechnung, storno, mahnung; eigene Formulare haben keinen."""
    __tablename__ = "form"
    id: Mapped[int] = pk()
    key: Mapped[str | None] = mapped_column(unique=True)
    name: Mapped[str]
    number_format: Mapped[str] = mapped_column(default="")
    layout_json: Mapped[str] = mapped_column(Text)
    archived: Mapped[bool] = mapped_column(default=False)


class Document(Base):
    """Angebot, Rechnung, Stornorechnung oder ausgefülltes eigenes Formular."""
    __tablename__ = "document"
    id: Mapped[int] = pk()
    kind: Mapped[str]                                        # angebot, rechnung, storno, formular
    status: Mapped[str] = mapped_column(default="entwurf")   # entwurf, offen, angenommen, abgelehnt, storniert
    number: Mapped[str | None] = mapped_column(unique=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contact.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("project.id"))
    ref_id: Mapped[int | None] = mapped_column(ForeignKey("document.id"))  # Angebot bzw. stornierte Rechnung
    doc_date: Mapped[date]
    service_from: Mapped[date | None]
    service_to: Mapped[date | None]
    due_date: Mapped[date | None]    # bei Angeboten: gültig bis
    title: Mapped[str] = mapped_column(default="")
    intro: Mapped[str] = mapped_column(Text, default="")
    outro: Mapped[str] = mapped_column(Text, default="")
    buyer_ref: Mapped[str] = mapped_column(default="")
    tax_mode: Mapped[str] = mapped_column(default="klein")   # vorbereitet für Regelbesteuerung
    total_cents: Mapped[int] = mapped_column(default=0)
    buyer_json: Mapped[str] = mapped_column(Text, default="")
    seller_json: Mapped[str] = mapped_column(Text, default="")
    finalized_at: Mapped[datetime | None]
    file: Mapped[str] = mapped_column(default="")
    sha256: Mapped[str] = mapped_column(default="")
    sent_at: Mapped[datetime | None]
    form_id: Mapped[int | None] = mapped_column(ForeignKey("form.id"))
    fields_json: Mapped[str] = mapped_column(Text, default="", server_default="")  # Werte der Eingabefelder
    form: Mapped[Form | None] = relationship()
    contact: Mapped[Contact] = relationship()
    project: Mapped[Project | None] = relationship()
    ref: Mapped["Document | None"] = relationship(remote_side=[id])
    lines: Mapped[list["Line"]] = relationship(
        back_populates="document", order_by="Line.pos", cascade="all, delete-orphan")
    payments: Mapped[list["Payment"]] = relationship(back_populates="document", order_by="Payment.day")
    dunnings: Mapped[list["Dunning"]] = relationship(back_populates="document", order_by="Dunning.id")

    @property
    def is_invoice(self) -> bool:
        return self.kind in ("rechnung", "storno")

    @property
    def label(self) -> str:
        return {"angebot": "Angebot", "rechnung": "Rechnung", "storno": "Stornorechnung"}.get(self.kind) or (
            self.form.name if self.form else "Formular")

    @property
    def paid_cents(self) -> int:
        return sum(p.amount_cents for p in self.payments if not p.voided)

    @property
    def open_cents(self) -> int:
        if not self.is_invoice or not self.finalized_at or self.status == "storniert":
            return 0
        if self.kind == "storno":  # nur bereits Gezahltes muss zurück
            return -(self.ref.paid_cents if self.ref else 0) - self.paid_cents
        return self.total_cents - self.paid_cents

    def state(self, today: date) -> str:
        """Anzeigestatus: was auf dem Stempel steht."""
        if self.kind == "formular":
            return {"offen": "fertig", "storniert": "ungültig"}.get(self.status, self.status)
        if self.kind == "angebot" or self.status in ("entwurf", "storniert"):
            if self.kind == "angebot" and self.status == "offen" and self.due_date and self.due_date < today:
                return "abgelaufen"
            return self.status
        if self.kind == "storno":
            return "erstattung offen" if self.open_cents < 0 else "storno"
        if self.open_cents <= 0:
            return "bezahlt"
        if self.due_date and self.due_date < today:
            return "überfällig"
        return "teilbezahlt" if self.paid_cents else "offen"


class Line(Base):
    __tablename__ = "line"
    id: Mapped[int] = pk()
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    pos: Mapped[int]
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, default="")
    qty: Mapped[str] = mapped_column(default="1")  # Dezimalzahl als Text, verlustfrei
    unit: Mapped[str] = mapped_column(default="Stk")
    price_cents: Mapped[int] = mapped_column(default=0)
    tax_rate: Mapped[int] = mapped_column(default=0)
    total_cents: Mapped[int] = mapped_column(default=0)
    document: Mapped[Document] = relationship(back_populates="lines")

    @property
    def quantity(self) -> Decimal:
        return Decimal(self.qty)


class Payment(Base):
    __tablename__ = "payment"
    id: Mapped[int] = pk()
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    day: Mapped[date]
    amount_cents: Mapped[int]
    method: Mapped[str] = mapped_column(default="Überweisung")
    voided: Mapped[bool] = mapped_column(default=False)
    document: Mapped[Document] = relationship(back_populates="payments")


class Dunning(Base):
    __tablename__ = "dunning"
    id: Mapped[int] = pk()
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    level: Mapped[int]
    day: Mapped[date]
    due_date: Mapped[date]
    fee_cents: Mapped[int] = mapped_column(default=0)
    file: Mapped[str] = mapped_column(default="")
    sent_at: Mapped[datetime | None]
    document: Mapped[Document] = relationship(back_populates="dunnings")


class Recurring(Base):
    """Vorlage, aus der regelmäßig Rechnungsentwürfe entstehen."""
    __tablename__ = "recurring"
    id: Mapped[int] = pk()
    contact_id: Mapped[int] = mapped_column(ForeignKey("contact.id"))
    title: Mapped[str] = mapped_column(default="")
    template_json: Mapped[str] = mapped_column(Text)
    months: Mapped[int] = mapped_column(default=1)
    anchor_day: Mapped[int] = mapped_column(default=1)
    next_date: Mapped[date]
    active: Mapped[bool] = mapped_column(default=True)
    contact: Mapped[Contact] = relationship()


class Expense(Base):
    """Beleg: Ausgabe oder sonstige Einnahme."""
    __tablename__ = "expense"
    id: Mapped[int] = pk()
    number: Mapped[str | None] = mapped_column(unique=True)
    kind: Mapped[str] = mapped_column(default="ausgabe")     # ausgabe, einnahme
    status: Mapped[str] = mapped_column(default="entwurf")   # entwurf, gebucht, storniert
    supplier: Mapped[str] = mapped_column(default="")
    invoice_no: Mapped[str] = mapped_column(default="")
    doc_date: Mapped[date | None]
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(default="")
    amount_cents: Mapped[int] = mapped_column(default=0)     # brutto
    paid_date: Mapped[date | None]
    tax_year: Mapped[int | None]      # abweichendes Jahr (10-Tage-Regel)
    useful_years: Mapped[int | None]  # Nutzungsdauer bei Anlagegütern
    file: Mapped[str] = mapped_column(default="")
    file_name: Mapped[str] = mapped_column(default="")
    sha256: Mapped[str] = mapped_column(default="")
    paperless_id: Mapped[int | None]                              # Dokument in Paperless-ngx
    paperless_task: Mapped[str] = mapped_column(default="")
    paperless_state: Mapped[str] = mapped_column(default="")      # leer, wartet, ok, fehler: …


class BankAccount(Base):
    __tablename__ = "bank_account"
    id: Mapped[int] = pk()
    name: Mapped[str]
    iban: Mapped[str] = mapped_column(default="")


class BankTx(Base):
    __tablename__ = "bank_tx"
    id: Mapped[int] = pk()
    account_id: Mapped[int] = mapped_column(ForeignKey("bank_account.id"))
    day: Mapped[date]
    amount_cents: Mapped[int]
    name: Mapped[str] = mapped_column(default="")
    purpose: Mapped[str] = mapped_column(Text, default="")
    fingerprint: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(default="offen")  # offen, zugeordnet, ignoriert
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payment.id"))
    expense_id: Mapped[int | None] = mapped_column(ForeignKey("expense.id"))
    account: Mapped[BankAccount] = relationship()
    payment: Mapped[Payment | None] = relationship()
    expense: Mapped[Expense | None] = relationship()


class Audit(Base):
    """Änderungsprotokoll. Jeder Eintrag enthält den Hash des vorigen."""
    __tablename__ = "audit"
    id: Mapped[int] = pk()
    ts: Mapped[datetime]
    user: Mapped[str]
    action: Mapped[str]
    entity: Mapped[str]
    entity_id: Mapped[str]
    details: Mapped[str] = mapped_column(Text, default="")
    prev_hash: Mapped[str]
    hash: Mapped[str]
