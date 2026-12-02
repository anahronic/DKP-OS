# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Цифровые подписи: создание сертификата, подписание PDF, проверка подписей."""
import datetime as dt
import os
import tempfile
from io import BytesIO

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID, ObjectIdentifier

from .utils import FONT_FILE
from .i18n import _t

DOCUMENT_SIGNING_OID = ObjectIdentifier("1.3.6.1.4.1.311.10.3.12")


# ---------------------------------------------------------------- сертификат
def _write_atomic(path, data: bytes, before_replace=None):
    """Безопасная атомарная запись (core.safefile, QA-001-001): подписанный PDF может заменять исходный."""
    from .core import safefile
    safefile.write_bytes(path, data, before_replace=before_replace)


def create_self_signed_pfx(path, common_name, email="", org="", country="",
                           password="", years=5):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
    if org:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, org))
    if country:
        attrs.append(x509.NameAttribute(NameOID.COUNTRY_NAME, country.upper()[:2]))
    if email:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, email))
    name = x509.Name(attrs)
    now = dt.datetime.now(dt.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365 * years))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=True, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=False,
            crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage(
            [ExtendedKeyUsageOID.EMAIL_PROTECTION, DOCUMENT_SIGNING_OID]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                       critical=False)
    )
    if email:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.RFC822Name(email)]), critical=False)
    cert = builder.sign(key, hashes.SHA256())
    enc = (serialization.BestAvailableEncryption(password.encode())
           if password else serialization.NoEncryption())
    data = pkcs12.serialize_key_and_certificates(
        common_name.encode(), key, cert, None, enc)
    _write_atomic(path, data)
    # открытая часть — чтобы отправлять получателям для проверки
    _write_atomic(str(path).rsplit(".", 1)[0] + ".cer", cert.public_bytes(serialization.Encoding.DER))
    return path


def pfx_info(path, password):
    with open(path, "rb") as f:
        key, cert, extra = pkcs12.load_key_and_certificates(
            f.read(), password.encode() if password else None)
    if cert is None:
        raise ValueError(_t("В файле нет сертификата"))
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return {
        "name": cn[0].value if cn else cert.subject.rfc4514_string(),
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "valid_from": cert.not_valid_before_utc,
        "valid_to": cert.not_valid_after_utc,
    }


# ---------------------------------------------------------------- подписание
def existing_signature_names(data: bytes):
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.fields import enumerate_sig_fields
    r = PdfFileReader(BytesIO(data), strict=False)
    return [(name, value is not None) for name, value, _ in enumerate_sig_fields(r)]


def sign_pdf(data: bytes, out_path, pfx_path, password, *, page_index=0, box=None,
             field_name=None, reason="", location="", contact="", image_png=None,
             show_text=True, tsa_url="", before_replace=None):
    """Подписывает PDF (bytes) и записывает результат в out_path.

    box — (x0, y0, x1, y1) в координатах PDF (начало внизу слева) или None
    для невидимой подписи. Если field_name указывает на существующее пустое
    поле подписи — подписывается оно.
    """
    from pyhanko.sign import signers, fields, timestamps
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.layout import (SimpleBoxLayoutRule, AxisAlignment,
                                          Margins, InnerScaling)

    signer = signers.SimpleSigner.load_pkcs12(
        pfx_file=str(pfx_path), passphrase=password.encode() if password else None)
    if signer is None:
        raise ValueError(_t("Не удалось открыть сертификат. Проверьте пароль."))

    existing = dict(existing_signature_names(data))
    if field_name and field_name in existing:
        if existing[field_name]:
            raise ValueError(_t(f"Поле «{field_name}» уже подписано."))
        new_field = False
    else:
        n = 1
        while f"Signature{n}" in existing:
            n += 1
        field_name = field_name or f"Signature{n}"
        new_field = True

    w = IncrementalPdfFileWriter(BytesIO(data), strict=False)
    if new_field:
        spec = fields.SigFieldSpec(sig_field_name=field_name, on_page=page_index,
                                   box=tuple(box) if box else None)
        fields.append_signature_field(w, sig_field_spec=spec)

    meta = signers.PdfSignatureMetadata(
        field_name=field_name,
        reason=reason or None,
        location=location or None,
        contact_info=contact or None,
        md_algorithm="sha256",
    )

    style = None
    tmp_path = None
    if box:
        from pyhanko.stamp import StaticStampStyle
        from pyhanko.pdf_utils.content import ImportedPdfPage
        lines = []
        if show_text:
            cert = signer.signing_cert
            try:
                cn = cert.subject.native.get("common_name") or cert.subject.human_friendly
            except Exception:
                cn = "?"
            lines = [_t("Подписано цифровой подписью:"), str(cn),
                     _t("Дата: ") + dt.datetime.now().astimezone().strftime("%d.%m.%Y %H:%M:%S %z")]
            if reason:
                lines.append(_t("Причина: ") + reason)
            if location:
                lines.append(_t("Место: ") + location)
        w_box, h_box = abs(box[2] - box[0]), abs(box[3] - box[1])
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        _appearance_pdf(tmp_path, w_box, h_box, lines, image_png)
        style = StaticStampStyle(
            background=ImportedPdfPage(tmp_path), border_width=0,
            background_layout=SimpleBoxLayoutRule(
                x_align=AxisAlignment.ALIGN_MID, y_align=AxisAlignment.ALIGN_MID,
                margins=Margins(), inner_content_scaling=InnerScaling.STRETCH_TO_FIT))

    try:
        timestamper = timestamps.HTTPTimeStamper(tsa_url) if tsa_url else None
        pdf_signer = signers.PdfSigner(meta, signer=signer, stamp_style=style,
                                       timestamper=timestamper)
        out = BytesIO()
        pdf_signer.sign_pdf(w, output=out)
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    # подписанный PDF может заменять исходный файл; before_replace — например, закрыть открытый документ
    _write_atomic(out_path, out.getvalue(), before_replace=before_replace)
    return field_name


def _appearance_pdf(path, w, h, lines, image_png):
    """Внешний вид видимой подписи: векторная страница размером с поле."""
    from .pdfengine import fitz
    doc = fitz.open()
    page = doc.new_page(width=w, height=h)
    text_rect = fitz.Rect(3, 2, w - 3, h - 2)
    if image_png:
        if lines:
            img_rect = fitz.Rect(2, 2, w * 0.45, h - 2)
            text_rect = fitz.Rect(w * 0.45 + 4, 2, w - 3, h - 2)
        else:
            img_rect = fitz.Rect(1, 1, w - 1, h - 1)
        page.insert_image(img_rect, stream=image_png, keep_proportion=True)
    if lines:
        if FONT_FILE:
            font = fitz.Font(fontfile=FONT_FILE)
            fontname, fontfile = "sigfont", FONT_FILE
        else:
            font = fitz.Font("helv")
            fontname, fontfile = "helv", None
        fs = 14.0
        while fs > 3:
            widest = max(font.text_length(line, fontsize=fs) for line in lines)
            if widest <= text_rect.width and len(lines) * fs * 1.2 <= text_rect.height:
                break
            fs -= 0.5
        total = len(lines) * fs * 1.2
        y = text_rect.y0 + (text_rect.height - total) / 2 + fs
        for line in lines:
            page.insert_text((text_rect.x0, y), line, fontsize=fs,
                             fontname=fontname, fontfile=fontfile, color=(0, 0, 0.35))
            y += fs * 1.2
    doc.save(path)
    doc.close()


# ---------------------------------------------------------------- проверка
def _cert_name(cert):
    try:
        return cert.subject.human_friendly
    except Exception:
        return str(cert.subject)


def verify_pdf(data: bytes, extra_trust_paths=()):
    """Возвращает список словарей с результатами проверки каждой подписи."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext
    from pyhanko.keys import load_cert_from_pemder

    import logging
    for name in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(name).setLevel(logging.CRITICAL)

    trust = []
    for p in extra_trust_paths:
        try:
            trust.append(load_cert_from_pemder(p))
        except Exception:
            pass

    r = PdfFileReader(BytesIO(data), strict=False)
    results = []
    for sig in r.embedded_signatures:
        item = {"field": sig.field_name}
        try:
            kw = {"allow_fetching": False}
            if trust:
                kw["extra_trust_roots"] = trust
            vc = ValidationContext(**kw)
            st = validate_pdf_signature(sig, vc)
            item.update(
                signer=_cert_name(st.signing_cert),
                time=st.signer_reported_dt,
                timestamp=(st.timestamp_validity.timestamp
                           if st.timestamp_validity else None),
                intact=st.intact,
                valid=st.valid,
                trusted=st.trusted,
                coverage=getattr(st.coverage, "name", str(st.coverage)),
                modification=getattr(st.modification_level, "name",
                                     str(st.modification_level)),
                summary=st.summary(),
                details=st.pretty_print_details(),
            )
            sd = sig.sig_object
            for key, label in (("/Reason", "reason"), ("/Location", "location"),
                               ("/ContactInfo", "contact")):
                if key in sd:
                    item[label] = str(sd[key])
        except Exception as e:  # повреждённая подпись и т.п.
            item.update(error=str(e), intact=False, valid=False, trusted=False)
        results.append(item)
    return results
