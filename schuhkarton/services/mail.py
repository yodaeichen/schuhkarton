import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from ..util import UserError


def send(c: dict, to: str, subject: str, body: str, attachments: list[tuple[str, bytes]] = ()) -> None:
    if not c["smtp_host"] or not (c["smtp_from"] or c["email"]):
        raise UserError("Der E-Mail-Versand ist noch nicht eingerichtet (Einstellungen, E-Mail).")
    sender = c["smtp_from"] or c["email"]
    if "@" not in to or any(ch in to + subject for ch in "\r\n"):
        raise UserError("Bitte eine gültige E-Mail-Adresse angeben.")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    m["Date"], m["Message-ID"] = formatdate(localtime=True), make_msgid(domain=sender.split("@")[-1].strip("> "))
    if c["smtp_bcc"]:
        m["Bcc"] = c["smtp_bcc"]
    m.set_content(body)
    for name, data in attachments:
        m.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    try:
        ctx, port = ssl.create_default_context(), int(c["smtp_port"])
        if c["smtp_security"] == "ssl":
            srv = smtplib.SMTP_SSL(c["smtp_host"], port, timeout=20, context=ctx)
        else:
            srv = smtplib.SMTP(c["smtp_host"], port, timeout=20)
        with srv:
            if c["smtp_security"] == "starttls":
                srv.starttls(context=ctx)
            if c["smtp_user"]:
                srv.login(c["smtp_user"], c["smtp_password"])
            srv.send_message(m)
    except (OSError, smtplib.SMTPException, ValueError) as e:
        raise UserError(f"E-Mail wurde nicht verschickt: {e}") from None
