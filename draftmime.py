"""Build and edit Thunderbird MIME drafts, including inline images and replies."""

import base64
import datetime
import html as htmllib
import mimetypes
import os
import re
import secrets
import string
import uuid
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, formataddr, getaddresses, parsedate_to_datetime
from pathlib import Path

DRAFT_INFO = "internal/draft; vcard=0; receipt=0; DSN=0; uuencode=0; attachmentreminder=0; deliveryformat=0"
KEEP_HEADERS = (
    "From",
    "To",
    "Cc",
    "Bcc",
    "Reply-To",
    "Subject",
    "In-Reply-To",
    "References",
    "Fcc",
    "X-Mozilla-Draft-Info",
    "X-Identity-Key",
    "X-Account-Key",
    "Content-Language",
)
MARKER = re.compile(
    r'<div\b[^>]*\bclass="[^"]*\b(?:moz-signature|moz-cite-prefix|moz-forward-container)\b[^"]*"'
    r'|<blockquote\b[^>]*\btype="cite"',
    re.I,
)
SIG_OPEN = re.compile(r'<div\b[^>]*\bclass="[^"]*\bmoz-signature\b[^"]*"[^>]*>', re.I)
SIG_ID = re.compile(r'data-compose-signature="([^"]*)"', re.I)
DIV = re.compile(r"<(/?)div\b[^>]*>", re.I)
BODY_OPEN = re.compile(r"<body\b[^>]*>", re.I)
BODY_CLOSE = re.compile(r"</body\s*>", re.I)
DATA_IMG = re.compile(r'(src=["\'])data:image/(png|jpeg|gif|webp);base64,([A-Za-z0-9+/=\s]+)(["\'])', re.I)
CID = re.compile(r'cid:([^"\'\s>)]+)', re.I)
CYRILLIC = re.compile("[А-Яа-яЁё]")


class DraftError(Exception):
    pass


# ---------- подписи ----------


def load_signatures(path=None):
    """Read an explicitly selected signature file, independent of the mail profile."""
    import json

    path = path or os.environ.get("AGENT_DRAFTS_SIGNATURES")
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pick_signature(settings, kind, lang, choice="auto"):
    """kind: new|reply|forward. choice: auto, none, id (full/short/english) или имя слота."""
    if not settings or choice == "none":
        return None
    sigs = settings["signatures"]
    if choice in (None, "auto"):
        sid = "english" if lang == "en" else settings["assignments"][kind]
        sig = next((s for s in sigs if s["id"] == sid), None)
    else:
        sig = next((s for s in sigs if choice.lower() in (s["id"].lower(), s["name"].lower())), None)
        if not sig:
            raise DraftError(
                f"нет подписи «{choice}»: есть " + ", ".join(f"{s['id']} ({s['name']})" for s in sigs)
            )
    return sig if sig and sig["html"].strip() else None


def signature_block(sig):
    if not sig:
        return ""
    body = re.sub(
        r"<img\b(?![^>]*moz-do-not-send)", '<img moz-do-not-send="false"', sig["html"], flags=re.I
    )
    return f'<div class="moz-signature" data-compose-signature="{htmllib.escape(sig["id"])}">{body}</div>'


# ---------- HTML ----------


def imap_utf7_decode(text):
    """Имена папок IMAP (modified UTF-7, RFC 3501): «&BDwEPQQ1-» → «мне», «&-» → «&»."""

    def one(m):
        if not m.group(1):
            return "&"
        b64 = m.group(1).replace(",", "/")
        return base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-16-be", "replace")

    return re.sub(r"&([^-]*)-", one, text)


def detect_lang(text):
    return "ru" if CYRILLIC.search(re.sub(r"<[^>]+>", " ", text)) else "en"


def body_fragment(path):
    """Тело из файла: .html — содержимое <body> или весь фрагмент; иначе текст, абзацы по пустой строке."""
    text = Path(path).read_text(encoding="utf-8")
    if not path.lower().endswith((".html", ".htm")):
        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        return "\n".join("<p>" + htmllib.escape(p).replace("\n", "<br>\n") + "</p>" for p in paras)
    m = BODY_OPEN.search(text)
    if m:
        end = BODY_CLOSE.search(text, m.end())
        return text[m.end() : end.start() if end else len(text)].strip()
    return text.strip()


def document(inner, font=None):
    style = f' style="font-family: {font.replace(chr(34), "&quot;")};"' if font else ""
    return (
        '<!DOCTYPE html>\n<html>\n  <head>\n    <meta http-equiv="content-type" content="text/html; charset=UTF-8">\n'
        f"  </head>\n  <body{style}>\n{inner}\n  </body>\n</html>\n"
    )


def split_body(doc):
    """(до текста включая <body>, текст письма, подпись/цитата и конец документа)."""
    b = BODY_OPEN.search(doc)
    start = b.end() if b else 0
    e = BODY_CLOSE.search(doc, start)
    end = e.start() if e else len(doc)
    m = MARKER.search(doc, start, end)
    cut = m.start() if m else end
    return doc[:start], doc[start:cut], doc[cut:]


def replace_text(doc, inner):
    head, _, tail = split_body(doc)
    return f"{head}\n{inner}\n{tail}"


def element_end(doc, start):
    depth = 0
    for t in DIV.finditer(doc, start):
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return t.end()
    return len(doc)


def current_signature(doc):
    head, text, _ = split_body(doc)
    m = SIG_OPEN.match(doc, len(head) + len(text))
    if not m:
        return None
    sid = SIG_ID.search(m.group(0))
    return sid.group(1) if sid else "unknown"


def set_signature(doc, block):
    """Заменить подпись перед цитатой (или вставить её туда); пустой block — убрать."""
    head, text, _ = split_body(doc)
    pos = len(head) + len(text)
    if SIG_OPEN.match(doc, pos):
        return doc[:pos] + block + doc[element_end(doc, pos) :]
    return doc[:pos] + block + ("\n" if block else "") + doc[pos:]


def html_to_text(doc):
    doc = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", "", doc)
    doc = re.sub(r"(?i)<(br|/p|/div|/tr|/li|/h\d)[^>]*>", "\n", doc)
    return re.sub(r"\n\s*\n+", "\n", htmllib.unescape(re.sub(r"<[^>]+>", "", doc))).strip()


def quote_block(original, lang):
    """Цитата исходного письма как у Thunderbird: .moz-cite-prefix и blockquote type=cite."""
    when = original["Date"] and parsedate_to_datetime(str(original["Date"])).astimezone()
    name, addr = getaddresses([str(original["From"] or "")])[0]
    who = name or addr
    stamp = when.strftime("%d.%m.%Y %H:%M") if when else ""
    prefix = f"{stamp}, {who} пишет:" if lang == "ru" else f"On {stamp}, {who} wrote:"
    part = original.get_body(preferencelist=("html", "plain"))
    if part is None:
        quoted = ""
    elif part.get_content_type() == "text/html":
        src = part.get_content()
        m = BODY_OPEN.search(src)
        if m:
            end = BODY_CLOSE.search(src, m.end())
            src = src[m.end() : end.start() if end else len(src)]
        quoted = re.sub(r"(?is)<script\b.*?</script>", "", src).strip()
    else:
        quoted = f'<pre class="moz-quote-pre" wrap="">{htmllib.escape(part.get_content())}</pre>'
    mid = str(original["Message-ID"] or "").strip().strip("<>")
    return (
        f'<div class="moz-cite-prefix">{htmllib.escape(prefix)}<br>\n</div>\n'
        f'<blockquote type="cite" cite="mid:{htmllib.escape(mid)}">\n{quoted}\n</blockquote>'
    )


# ---------- MIME ----------


def _token(n):
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


def _leaves(msg):
    """Части письма без захода внутрь вложенных писем (message/rfc822 — одна часть)."""
    if msg.get_content_type() == "message/rfc822" or not msg.is_multipart():
        yield msg
        return
    for part in msg.iter_parts():
        yield from _leaves(part)


def _is_attachment(part):
    disp = part.get_content_disposition()
    maintype = part.get_content_maintype()
    if disp == "attachment" or part.get_content_type() == "message/rfc822":
        return True
    if maintype == "text":
        return False
    if maintype == "image":
        return not part.get("Content-ID") and disp != "inline"
    return True


def inline_images(msg):
    """Картинки с Content-ID (подпись, картинки цитаты): {cid: (maintype, subtype, bytes, filename)}."""
    out = {}
    for part in _leaves(msg):
        cid = part.get("Content-ID")
        if cid and part.get_content_maintype() == "image" and not _is_attachment(part):
            out[cid.strip().strip("<>")] = (
                part.get_content_maintype(),
                part.get_content_subtype(),
                part.get_payload(decode=True),
                part.get_filename(),
            )
    return out


def attachment_parts(msg):
    """Вложения письма как части MIME (без тела и встроенных картинок)."""
    return [p for p in _leaves(msg) if p is not msg and _is_attachment(p)]


def file_part(path):
    if not os.path.isfile(path):
        raise DraftError(f"нет файла: {path}")
    data = Path(path).read_bytes()
    maintype, subtype = (mimetypes.guess_type(path)[0] or "application/octet-stream").split("/", 1)
    part = EmailMessage(policy=policy.default)
    part.set_content(
        data, maintype=maintype, subtype=subtype, disposition="attachment", filename=os.path.basename(path)
    )
    return part


HEADER_LINE = 78  # RFC 5322: строка заголовка не длиннее 78 символов
EW_MAX = 75  # RFC 2047: encoded-word не длиннее 75 символов
EW_PREFIX, EW_SUFFIX = "=?UTF-8?B?", "?="


def _ew_len(nbytes):
    return len(EW_PREFIX) + 4 * -(-nbytes // 3) + len(EW_SUFFIX)


def encode_words(text, first_room):
    """Весь текст подряд идущими encoded-word (UTF-8, base64), строки соединены переносом «\\n ».

    Пробелы остаются внутри закодированного текста, режется только по границе символа: по RFC 2047
    (п. 6.2) пробел между соседними encoded-word отбрасывается при чтении, поэтому снаружи слов
    ничего значимого быть не должно. first_room — место на первой строке после «Имя: ».
    """
    words, chunk, room = [], b"", min(first_room, EW_MAX)
    for ch in text:
        b = ch.encode("utf-8")
        if chunk and _ew_len(len(chunk) + len(b)) > room:
            words.append(chunk)
            chunk, room = b"", min(HEADER_LINE - 1, EW_MAX)
        chunk += b
    words.append(chunk)
    return "\n ".join(EW_PREFIX + base64.b64encode(w).decode("ascii") + EW_SUFFIX for w in words)


def _fold_ascii(text, first_room):
    """ASCII-тема с переносами перед пробелом; None, если слово не помещается в строку."""
    lines, line, room = [], "", first_room
    for token in re.findall(r" *[^ ]+", text):
        if line and len(line) + len(token) > room:
            lines.append(line)
            line, room = token, HEADER_LINE
        else:
            line += token
    lines.append(line)
    return (
        None
        if any(len(x) > (first_room if i == 0 else HEADER_LINE) for i, x in enumerate(lines))
        else "\n".join(lines)
    )


def subject_value(text, name="Subject"):
    """Значение заголовка темы, уже закодированное и перенесённое: кладётся в письмо как есть (set_raw).

    Своё кодирование вместо email.policy: Python (проверено на 3.11.13) при переносе длинной кириллической темы
    режет её на encoded-word и оставляет пробел между ними снаружи слов. Читатели по RFC 2047 этот
    пробел выбрасывают. Храним его внутри кодируемой строки.
    ASCII без «=?» идёт открытым текстом с переносами на пробелах; всё остальное (и пробелы по краям,
    которые читатель открытого текста срезал бы) — целиком encoded-word.
    """
    if "\r" in text or "\n" in text:
        raise DraftError("в теме перевод строки: тема должна быть одной строкой")
    room = HEADER_LINE - len(name) - 2
    if text.isascii() and text.isprintable() and "=?" not in text and text == text.strip():
        folded = _fold_ascii(text, room)
        if folded is not None:
            return folded
    return encode_words(text, room)


RAW_HEADERS = {"subject": subject_value}


def build(headers, doc, domain, images=None, attachments=()):
    """Собрать черновик. headers: [(имя, значение)], doc: HTML-документ, images: {cid: (...)}, attachments: части MIME."""
    images = dict(images or {})
    added = {}

    def to_cid(m):
        key = (m.group(2).lower(), re.sub(r"\s+", "", m.group(3)))
        if key not in added:
            cid = f"part{len(added) + 1}.{_token(8)}.{_token(8)}@{domain}"
            added[key] = cid
            ext = "jpg" if key[0] == "jpeg" else key[0]
            images[cid] = ("image", key[0], base64.b64decode(key[1]), f"{_token(16)}.{ext}")
        return f"{m.group(1)}cid:{added[key]}{m.group(4)}"

    doc = DATA_IMG.sub(to_cid, doc)
    used = set(CID.findall(doc))
    msg = EmailMessage(policy=policy.SMTP)
    msg.set_content(doc, subtype="html", charset="utf-8", cte="quoted-printable")
    for cid, (maintype, subtype, data, filename) in images.items():
        if cid in used:
            msg.add_related(
                data,
                maintype=maintype,
                subtype=subtype,
                cid=f"<{cid}>",
                disposition="inline",
                filename=filename or f"{_token(16)}.{subtype}",
            )
    if attachments:
        msg.make_mixed()
        for part in attachments:
            msg.attach(part)
    for name, value in headers:
        if not value:
            continue
        encode = RAW_HEADERS.get(name.lower())
        if encode:
            # Строки не длиннее 78: policy.SMTP (refold_source='long') оставит их как есть.
            msg.set_raw(name, encode(value, name))
        else:
            msg[name] = value
    if "MIME-Version" not in msg:
        msg["MIME-Version"] = "1.0"
    return msg.as_bytes(policy=policy.SMTP)


def base_headers(identity, to=(), cc=(), bcc=(), subject="", lang="ru", extra=()):
    domain = identity["email"].rsplit("@", 1)[-1]
    return [
        ("From", formataddr((identity.get("name") or "", identity["email"]))),
        ("To", ", ".join(to)),
        ("Cc", ", ".join(cc)),
        ("Bcc", ", ".join(bcc)),
        ("Subject", subject),
        *extra,
        ("Date", format_datetime(datetime.datetime.now().astimezone())),
        ("Message-ID", f"<{uuid.uuid4()}@{domain}>"),
        ("X-Mozilla-Draft-Info", DRAFT_INFO),
        ("X-Identity-Key", identity["id"]),
        ("Content-Language", "ru" if lang == "ru" else "en-US"),
    ]


def reply_headers(original, own_emails, all_recipients=True):
    """(to, cc, subject, extra) ответа: всем, кроме себя; References и In-Reply-To по исходному письму."""
    own = {e.lower() for e in own_emails}

    def pick(*values):
        return [
            formataddr((n, a))
            for n, a in getaddresses([str(v) for v in values if v])
            if a and a.lower() not in own
        ]

    to = pick(original["Reply-To"] or original["From"])
    cc = []
    if all_recipients:
        to += [a for a in pick(original["To"]) if a not in to]
        cc = [a for a in pick(original["Cc"]) if a not in to]
    # strip: тема, начатая со строки продолжения («Subject:\r\n\t=?koi8-r?…»), у Python приходит с ведущим табом.
    subject = "Re: " + re.sub(
        r"^((re|ответ)\s*:\s*)+", "", str(original["Subject"] or "").strip(), flags=re.I
    )
    mid = str(original["Message-ID"] or "").strip()
    refs = " ".join(x for x in (str(original["References"] or "").split() + [mid]) if x)
    return to, cc, subject, [("In-Reply-To", mid), ("References", refs)]


def rebuild(raw, identity, doc_change=None, add_files=(), header_change=None):
    """Новая версия сохранённого черновика: тот же состав, новый Message-ID и дата."""
    old = parse(raw)
    part = old.get_body(preferencelist=("html",))
    if part is None:
        raise DraftError("в черновике нет HTML-части: правка простого текста не поддерживается")
    doc = part.get_content()
    if doc_change:
        doc = doc_change(doc)
    headers = [(h, str(old[h])) for h in KEEP_HEADERS if old[h] is not None]
    keep = {h.lower() for h in KEEP_HEADERS}
    extra = [(k, str(v)) for k, v in old.items() if k.lower().startswith("x-") and k.lower() not in keep]
    if header_change:
        headers = header_change(headers)
    domain = identity["email"].rsplit("@", 1)[-1]
    headers += extra + [
        ("Date", format_datetime(datetime.datetime.now().astimezone())),
        ("Message-ID", f"<{uuid.uuid4()}@{domain}>"),
    ]
    attachments = attachment_parts(old) + [file_part(p) for p in add_files]
    return build(headers, doc, domain, inline_images(old), attachments)


def summary(raw):
    msg = parse(raw)
    part = msg.get_body(preferencelist=("html", "plain"))
    doc = part.get_content() if part is not None else ""
    is_html = part is not None and part.get_content_type() == "text/html"
    head, text, _ = split_body(doc) if is_html else ("", doc, "")
    return {
        "from": str(msg["From"] or ""),
        "to": str(msg["To"] or ""),
        "cc": str(msg["Cc"] or ""),
        "bcc": str(msg["Bcc"] or ""),
        "subject": str(msg["Subject"] or ""),
        "date": str(msg["Date"] or ""),
        "message_id": str(msg["Message-ID"] or ""),
        "in_reply_to": str(msg["In-Reply-To"] or ""),
        "language": str(msg["Content-Language"] or ""),
        "identity": str(msg["X-Identity-Key"] or ""),
        "signature": current_signature(doc) if is_html else None,
        "quote": bool(is_html and re.search(r'<blockquote\b[^>]*type="cite"', doc, re.I)),
        "text": html_to_text(text) if is_html else text,
        "attachments": [
            (p.get_filename(), p.get_content_type(), len(p.get_payload(decode=True) or b""))
            for p in attachment_parts(msg)
        ],
        "inline_images": len(inline_images(msg)),
    }
