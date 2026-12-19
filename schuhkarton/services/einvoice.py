"""E-Rechnung: CII-XML nach EN 16931 erzeugen (ZUGFeRD, XRechnung) und eingehende E-Rechnungen lesen."""
import io
import json

from facturx import generate_from_binary, get_xml_from_pdf
from lxml import etree

from ..util import UserError, cents, day

NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}
GUIDELINE = {
    "zugferd": "urn:cen.eu:en16931:2017",
    "xrechnung": "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0",
}
UNITS = {"Stk": "H87", "Std": "HUR", "Tag": "DAY", "Monat": "MON", "Pauschal": "LS", "km": "KMT", "m": "MTR",
         "m²": "MTK", "kg": "KGM", "Set": "SET"}


def _amt(c: int) -> str:
    return f"{'-' if c < 0 else ''}{abs(c) // 100}.{abs(c) % 100:02d}"


class _B:
    """Kleiner Helfer: b('ram:ID', 'x', schemeID='EM') hängt ein Element an und gibt es zurück."""

    def __init__(self, el):
        self.el = el

    def __call__(self, tag, text=None, **attrs):
        p, name = tag.split(":")
        e = etree.SubElement(self.el, f"{{{NS[p]}}}{name}", **attrs)
        if text is not None:
            e.text = str(text)
        return _B(e)

    def date(self, tag, d):
        self(tag)("udt:DateTimeString", d.strftime("%Y%m%d"), format="102")


def _party(parent: _B, tag: str, p: dict, contact: dict | None = None) -> None:
    b = parent(tag)
    b("ram:Name", p["name"])
    if contact:
        c = b("ram:DefinedTradeContact")
        c("ram:PersonName", contact["name"])
        if contact["phone"]:
            c("ram:TelephoneUniversalCommunication")("ram:CompleteNumber", contact["phone"])
        if contact["email"]:
            c("ram:EmailURIUniversalCommunication")("ram:URIID", contact["email"])
    a = b("ram:PostalTradeAddress")
    a("ram:PostcodeCode", p["zip"])
    a("ram:LineOne", p["street"])
    if p.get("extra"):
        a("ram:LineTwo", p["extra"])
    a("ram:CityName", p["city"])
    a("ram:CountryID", p["country"] or "DE")
    if p.get("email"):
        b("ram:URIUniversalCommunication")("ram:URIID", p["email"], schemeID="EM")
    if p.get("tax_number"):
        b("ram:SpecifiedTaxRegistration")("ram:ID", p["tax_number"], schemeID="FC")
    if p.get("vat_id"):
        b("ram:SpecifiedTaxRegistration")("ram:ID", p["vat_id"].replace(" ", ""), schemeID="VA")


def build_xml(doc, profile: str = "zugferd") -> bytes:
    seller, buyer = json.loads(doc.seller_json), json.loads(doc.buyer_json)
    if profile == "xrechnung":
        missing = [label for label, ok in (
            ("Leitweg-ID oder Kundenreferenz", doc.buyer_ref), ("E-Mail-Adresse des Kunden", buyer["email"]),
            ("eigene Telefonnummer", seller["phone"]), ("eigene E-Mail-Adresse", seller["email"]),
            ("eigene IBAN", seller["iban"])) if not ok]
        if missing:
            raise UserError("Für eine XRechnung fehlt: " + ", ".join(missing) + ".")
    root = etree.Element(f"{{{NS['rsm']}}}CrossIndustryInvoice", nsmap=NS)
    r = _B(root)
    ctx = r("rsm:ExchangedDocumentContext")
    ctx("ram:BusinessProcessSpecifiedDocumentContextParameter")("ram:ID", "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0")
    ctx("ram:GuidelineSpecifiedDocumentContextParameter")("ram:ID", GUIDELINE[profile])
    h = r("rsm:ExchangedDocument")
    h("ram:ID", doc.number)
    h("ram:TypeCode", "384" if doc.kind == "storno" else "380")
    h.date("ram:IssueDateTime", doc.doc_date)
    for text in (doc.intro, doc.outro):
        if text:
            h("ram:IncludedNote")("ram:Content", text)

    t = r("rsm:SupplyChainTradeTransaction")
    for ln in doc.lines:
        i = t("ram:IncludedSupplyChainTradeLineItem")
        i("ram:AssociatedDocumentLineDocument")("ram:LineID", ln.pos)
        prod = i("ram:SpecifiedTradeProduct")
        prod("ram:Name", ln.name)
        if ln.description:
            prod("ram:Description", ln.description)
        i("ram:SpecifiedLineTradeAgreement")("ram:NetPriceProductTradePrice")("ram:ChargeAmount", _amt(ln.price_cents))
        i("ram:SpecifiedLineTradeDelivery")("ram:BilledQuantity", ln.qty, unitCode=UNITS.get(ln.unit, "C62"))
        st = i("ram:SpecifiedLineTradeSettlement")
        tax = st("ram:ApplicableTradeTax")
        tax("ram:TypeCode", "VAT")
        tax("ram:CategoryCode", "E")
        tax("ram:RateApplicablePercent", "0")
        st("ram:SpecifiedTradeSettlementLineMonetarySummation")("ram:LineTotalAmount", _amt(ln.total_cents))

    ag = t("ram:ApplicableHeaderTradeAgreement")
    if doc.buyer_ref:
        ag("ram:BuyerReference", doc.buyer_ref)
    _party(ag, "ram:SellerTradeParty", seller,
           {"name": seller["owner"] or seller["name"], "phone": seller["phone"], "email": seller["email"]})
    _party(ag, "ram:BuyerTradeParty", buyer)
    t("ram:ApplicableHeaderTradeDelivery")("ram:ActualDeliverySupplyChainEvent").date(
        "ram:OccurrenceDateTime", doc.service_to or doc.service_from or doc.doc_date)

    st = t("ram:ApplicableHeaderTradeSettlement")
    st("ram:PaymentReference", doc.number)
    st("ram:InvoiceCurrencyCode", "EUR")
    pm = st("ram:SpecifiedTradeSettlementPaymentMeans")
    if seller["iban"]:
        pm("ram:TypeCode", "58")
        acc = pm("ram:PayeePartyCreditorFinancialAccount")
        acc("ram:IBANID", seller["iban"].replace(" ", ""))
        acc("ram:AccountName", seller["name"])
        if seller["bic"]:
            pm("ram:PayeeSpecifiedCreditorFinancialInstitution")("ram:BICID", seller["bic"].replace(" ", ""))
    else:
        pm("ram:TypeCode", "1")
    tax = st("ram:ApplicableTradeTax")
    tax("ram:CalculatedAmount", "0.00")
    tax("ram:TypeCode", "VAT")
    tax("ram:ExemptionReason", seller["ku_hint"])
    tax("ram:BasisAmount", _amt(doc.total_cents))
    tax("ram:CategoryCode", "E")
    tax("ram:RateApplicablePercent", "0")
    if doc.service_from and doc.service_to:
        per = st("ram:BillingSpecifiedPeriod")
        per.date("ram:StartDateTime", doc.service_from)
        per.date("ram:EndDateTime", doc.service_to)
    terms = st("ram:SpecifiedTradePaymentTerms")
    if doc.due_date:
        terms.date("ram:DueDateDateTime", doc.due_date)
    else:
        terms("ram:Description", "Storno, keine Zahlung erforderlich")
    total = _amt(doc.total_cents)
    m = st("ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    m("ram:LineTotalAmount", total)
    m("ram:TaxBasisTotalAmount", total)
    m("ram:TaxTotalAmount", "0.00", currencyID="EUR")
    m("ram:GrandTotalAmount", total)
    m("ram:DuePayableAmount", total)
    if doc.kind == "storno":
        ref = st("ram:InvoiceReferencedDocument")
        ref("ram:IssuerAssignedID", doc.ref.number)
        fd = etree.SubElement(ref.el, f"{{{NS['ram']}}}FormattedIssueDateTime")
        ds = etree.SubElement(fd, "{urn:un:unece:uncefact:data:standard:QualifiedDataType:100}DateTimeString",
                              nsmap={"qdt": "urn:un:unece:uncefact:data:standard:QualifiedDataType:100"}, format="102")
        ds.text = doc.ref.doc_date.strftime("%Y%m%d")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def embed(pdf: bytes, xml: bytes, title: str, author: str) -> bytes:
    """Bettet das XML in das PDF ein; Ergebnis ist eine ZUGFeRD-/Factur-X-Rechnung (Profil EN 16931)."""
    return generate_from_binary(
        pdf, xml, flavor="factur-x", level="en16931", check_xsd=True, check_schematron=False,
        pdf_metadata={"author": author, "title": title, "subject": title, "keywords": "Rechnung, ZUGFeRD"},
        lang="de-DE")


# ---------------------------------------------------------------- Eingang

_PARSER = dict(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _x(root, *paths):
    for p in paths:
        for hit in root.xpath(p):
            text = hit if isinstance(hit, str) else hit.text
            if text and text.strip():
                return text.strip()
    return ""


def _n(path: str) -> str:
    """'a/b' -> Pfad über lokale Namen, unabhängig vom Namensraum."""
    return "/".join(f"*[local-name()='{p}']" for p in path.split("/"))


def read(data: bytes, is_pdf: bool) -> dict | None:
    """Liest ZUGFeRD/Factur-X (PDF oder XML) sowie XRechnung in CII und UBL. None = keine E-Rechnung."""
    try:
        if is_pdf:
            name, xml = get_xml_from_pdf(io.BytesIO(data), check_xsd=False)
            if not xml:
                return None
        else:
            xml = data
        root = etree.fromstring(xml, etree.XMLParser(**_PARSER))
    except Exception:  # beschädigte Dateien sollen den Upload nicht verhindern
        return None
    kind = etree.QName(root).localname
    if kind == "CrossIndustryInvoice":
        tx = "SupplyChainTradeTransaction/ApplicableHeaderTrade"
        f = {
            "invoice_no": _x(root, _n("ExchangedDocument/ID")),
            "doc_date": _x(root, _n("ExchangedDocument/IssueDateTime/DateTimeString")),
            "supplier": _x(root, _n(tx + "Agreement/SellerTradeParty/Name")),
            "amount": _x(root, _n(tx + "Settlement/SpecifiedTradeSettlementHeaderMonetarySummation/GrandTotalAmount")),
            "currency": _x(root, _n(tx + "Settlement/InvoiceCurrencyCode")),
            "items": root.xpath(_n("SupplyChainTradeTransaction/IncludedSupplyChainTradeLineItem/SpecifiedTradeProduct/Name")),
        }
        credit = _x(root, _n("ExchangedDocument/TypeCode")) == "381"
    elif kind in ("Invoice", "CreditNote"):
        f = {
            "invoice_no": _x(root, _n("ID")), "doc_date": _x(root, _n("IssueDate")),
            "supplier": _x(root, _n("AccountingSupplierParty/Party/PartyName/Name"),
                           _n("AccountingSupplierParty/Party/PartyLegalEntity/RegistrationName")),
            "amount": _x(root, _n("LegalMonetaryTotal/TaxInclusiveAmount")),
            "currency": _x(root, _n("DocumentCurrencyCode")),
            "items": root.xpath(_n(f"{kind}Line/Item/Name")),
        }
        credit = kind == "CreditNote"
    else:
        return None
    try:
        amount = cents(f["amount"]) if f["currency"] in ("", "EUR") else 0
        d = day(f["doc_date"])
    except UserError:
        amount, d = 0, None
    return {"invoice_no": f["invoice_no"], "supplier": f["supplier"], "doc_date": d,
            "amount_cents": -abs(amount) if credit else amount,
            "description": ", ".join(e.text.strip() for e in f["items"] if e.text)[:300],
            "xml": xml}
