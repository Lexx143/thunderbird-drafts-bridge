#!/usr/bin/env python3
"""tb_draft — почта Thunderbird в фоне: чтение всех папок и черновики, без окон и без пароля ящика.
Ничего не отправляет, не перемещает и не удаляет.

Работает через дополнение Agent Drafts Bridge (см. README): оно читает папки и письма через сам
Thunderbird, обновляет папки с сервера, кладёт черновики в папку черновиков и правит открытые окна.

Чтение:
  tb_draft.py recent [часов=24] [--no-refresh]       что пришло во все папки учётки: дата | папка | от | тема | Message-ID
  tb_draft.py mail <Message-ID|id> [--save ПАПКА]    письмо целиком: адреса, текст, вложения (--save сохраняет их)
  tb_draft.py folders                                 папки учётки: всего | непрочитано | путь
  tb_draft.py refresh [часть имени папки]             обновить папки с сервера (все или подходящие)
  --all-accounts у recent/folders/refresh - все учётки.

Черновики:
  tb_draft.py status                                  мост, учётка, папка черновиков
  tb_draft.py new --to A[,B] [--cc ..] [--bcc ..] --subject S --body F.html [--attach PATH]...
                  [--lang ru|en] [--sig auto|none|full|short|english]
  tb_draft.py reply <Message-ID> --body F.html [--sender-only] [--no-quote] [--attach PATH]... [--lang] [--sig]
  tb_draft.py drafts [N]                              последние черновики: id | дата | кому | тема
  tb_draft.py show <черновик>                         адреса, подпись, вложения и текст черновика
  tb_draft.py edit <черновик> [--body F.html] [--attach PATH]... [--sig ..] [--subject S] [--to ..] [--cc ..]
  tb_draft.py windows                                 открытые окна письма
  tb_draft.py window <tabId> [--body F.html] [--attach PATH]... [--sig ..] [--save]

<черновик> — id из «drafts», Message-ID или часть темы (берётся последний такой).
Подпись: auto — по языку (en → English) и типу письма (новое/ответ), по настройкам AGENT_DRAFTS_SIGNATURES.
Язык по умолчанию определяется по тексту тела: есть кириллица — ru, иначе en.
Старая версия черновика после edit остаётся в папке черновиков.
"""

import argparse
import base64
import datetime
import json
import mimetypes
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import draftmime as dm  # noqa: E402

SOCKET = os.environ.get("AGENT_DRAFTS_SOCKET") or os.path.expanduser(
    "~/Library/Application Support/agent-drafts-bridge/bridge.sock"
)


class BridgeError(Exception):
    pass


def call(cmd, timeout=300, **args):
    if not os.path.exists(SOCKET):
        raise BridgeError("Мост не запущен. Проверьте хост и дополнение, затем откройте Thunderbird.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout + 15)
        try:
            s.connect(SOCKET)
        except (ConnectionRefusedError, FileNotFoundError):
            raise BridgeError("мост не отвечает: Thunderbird закрыт, сокет остался от прошлого запуска")
        s.sendall(json.dumps({"cmd": cmd, "args": args, "timeout": timeout}).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            data += chunk
    answer = json.loads(data or b'{"ok": false, "error": "EMPTY_ANSWER"}')
    if not answer.get("ok"):
        raise BridgeError(answer.get("error"))
    return answer["result"]


def split_addrs(values):
    out = []
    for v in values or []:
        out += [a.strip() for a in v.split(",") if a.strip()]
    return out


def identity(args):
    return call("ping", identity=args.identity)


def raw_of(message_id):
    got = call("raw", messageId=message_id)
    return got["header"], base64.b64decode(got["raw"])


def put(raw, args):
    return call("import", raw=base64.b64encode(raw).decode(), identity=args.identity)


def resolve_draft(ref, args):
    drafts = call("drafts", identity=args.identity, limit=500)["messages"]
    if ref.isdigit():
        hits = [m for m in drafts if m["id"] == int(ref)]
    elif "@" in ref:
        hits = [m for m in drafts if m["headerMessageId"] == ref.strip("<>")]
    else:
        hits = [m for m in drafts if ref.lower() in (m["subject"] or "").lower()]
    if not hits:
        raise BridgeError(f"черновик «{ref}» не найден в папке черновиков")
    return hits[-1]["id"]


def print_draft(header, raw=None):
    info = dm.summary(raw) if raw else {}
    print(f"черновик id={header['id']} | папка {header['folder']['name'] if header.get('folder') else '?'}")
    print(f"  тема: {header['subject']}")
    print(f"  кому: {', '.join(header.get('recipients') or [])}")
    if header.get("ccList"):
        print(f"  копия: {', '.join(header['ccList'])}")
    if info:
        print(
            f"  подпись: {info['signature'] or 'нет'} | язык: {info['language']} | цитата: {'да' if info['quote'] else 'нет'}"
            f" | картинок в теле: {info['inline_images']}"
        )
        for name, ctype, size in info["attachments"]:
            print(f"  вложение: {name} ({ctype}, {size} байт)")
    print(f"  Message-ID: {header['headerMessageId']}")


def body_and_lang(args):
    inner = dm.body_fragment(args.body)
    return inner, args.lang or dm.detect_lang(inner)


def cmd_status(args):
    info = identity(args)
    d = info["drafts"]
    print(f"мост {info['bridge']}, Thunderbird {info['thunderbird']}")
    print(f"учётка: {info['identity']['name']} <{info['identity']['email']}> ({info['identity']['id']})")
    print(f"черновики: {d['name']} ({d['id']})")
    sigs = dm.load_signatures()
    print(
        "подписи: "
        + (
            ", ".join(f"{s['id']}={s['name']}" for s in sigs["signatures"])
            if sigs
            else "не найдены, письма будут без подписи"
        )
    )


def cmd_new(args):
    ident = identity(args)["identity"]
    inner, lang = body_and_lang(args)
    settings = dm.load_signatures()
    sig = dm.pick_signature(settings, "new", lang, args.sig)
    doc = dm.document(inner + "\n" + dm.signature_block(sig), (settings or {}).get("bodyFont"))
    headers = dm.base_headers(
        ident, split_addrs(args.to), split_addrs(args.cc), split_addrs(args.bcc), args.subject, lang
    )
    raw = dm.build(
        headers, doc, ident["email"].rsplit("@", 1)[-1], attachments=[dm.file_part(p) for p in args.attach]
    )
    print_draft(put(raw, args), raw)


def cmd_reply(args):
    ident = identity(args)["identity"]
    hits = call("find", headerMessageId=args.message_id.strip("<>"))
    if not hits:
        raise BridgeError(f"письмо {args.message_id} не найдено в Thunderbird")
    _, original_raw = raw_of(hits[0]["id"])
    original = dm.parse(original_raw)
    inner, lang = body_and_lang(args)
    settings = dm.load_signatures()
    sig = dm.pick_signature(settings, "reply", lang, args.sig)
    to, cc, subject, extra = dm.reply_headers(original, [ident["email"]], not args.sender_only)
    parts = [inner, dm.signature_block(sig)]
    images = {}
    if not args.no_quote:
        parts.append(dm.quote_block(original, lang))
        images = dm.inline_images(original)
    doc = dm.document("\n".join(p for p in parts if p), (settings or {}).get("bodyFont"))
    headers = dm.base_headers(ident, to, cc, [], subject, lang, extra)
    raw = dm.build(
        headers, doc, ident["email"].rsplit("@", 1)[-1], images, [dm.file_part(p) for p in args.attach]
    )
    print_draft(put(raw, args), raw)


def cmd_drafts(args):
    got = call("drafts", identity=args.identity, limit=args.n)
    print(f"папка: {got['folder']['name']}")
    for m in got["messages"]:
        when = datetime.datetime.fromisoformat(m["date"].replace("Z", "+00:00")).astimezone()
        print(f"{m['id']} | {when:%d.%m %H:%M} | {', '.join(m['recipients'] or [])[:50]} | {m['subject']}")


def cmd_show(args):
    header, raw = raw_of(resolve_draft(args.draft, args))
    print_draft(header, raw)
    print("\n" + dm.summary(raw)["text"][: args.chars])


def cmd_edit(args):
    ident = identity(args)["identity"]
    old_id = resolve_draft(args.draft, args)
    header, raw = raw_of(old_id)
    settings = dm.load_signatures()

    def change_doc(doc):
        if args.body:
            doc = dm.replace_text(doc, dm.body_fragment(args.body))
        if args.sig:
            kind = "reply" if dm.parse(raw)["In-Reply-To"] else "new"
            lang = args.lang or dm.detect_lang(dm.split_body(doc)[1])
            doc = dm.set_signature(
                doc, dm.signature_block(dm.pick_signature(settings, kind, lang, args.sig))
            )
        return doc

    def change_headers(headers):
        new = {"To": args.to, "Cc": args.cc, "Subject": args.subject}
        out = []
        for name, value in headers:
            if name in new and new[name] is not None:
                value = ", ".join(split_addrs([new[name]])) if name != "Subject" else new[name]
                new[name] = None
            out.append((name, value))
        return out + [
            (k, ", ".join(split_addrs([v])) if k != "Subject" else v)
            for k, v in new.items()
            if v is not None
        ]

    new_raw = dm.rebuild(raw, ident, change_doc, args.attach, change_headers)
    created = put(new_raw, args)
    print(f"прежняя версия id={old_id} остаётся в черновиках")
    print_draft(created, new_raw)


def cmd_windows(args):
    wins = call("composeList")
    if not wins:
        print("открытых окон письма нет")
    for w in wins:
        to = ", ".join(w["to"] if isinstance(w["to"], list) else [str(w["to"])])
        print(f"tab {w['tabId']} | {w['type']} | {to[:50]} | {w['subject']}")


def cmd_window(args):
    got = call("composeGet", tabId=args.tab)
    details, doc = got["details"], got["details"].get("body") or ""
    if details.get("isPlainText") and (args.body or args.sig):
        raise BridgeError("окно в режиме простого текста: подпись и HTML не применяются")
    changed = False
    if args.body:
        doc = dm.replace_text(doc, dm.body_fragment(args.body))
        changed = True
    if args.sig:
        lang = args.lang or dm.detect_lang(dm.split_body(doc)[1])
        kind = "reply" if details.get("type") in ("reply", "forward") else "new"
        doc = dm.set_signature(
            doc, dm.signature_block(dm.pick_signature(dm.load_signatures(), kind, lang, args.sig))
        )
        changed = True
    if changed:
        call("composeSet", tabId=args.tab, details={"body": doc})
    for path in args.attach:
        data = base64.b64encode(dm.file_part(path).get_payload(decode=True)).decode()
        a = call(
            "composeAttach",
            tabId=args.tab,
            name=os.path.basename(path),
            data=data,
            type=mimetypes.guess_type(path)[0] or "application/octet-stream",
        )
        print(f"вложение добавлено: {a['name']} ({a['size']} байт)")
    if args.save:
        saved = call("composeSave", tabId=args.tab)
        for m in saved["messages"]:
            print(f"сохранён в {m['folder']['name']}: id={m['id']} {m['subject']}")
    got = call("composeGet", tabId=args.tab)
    d = got["details"]
    print(
        f"tab {args.tab} | {d['type']} | тема: {d['subject']} | подпись: {dm.current_signature(d.get('body') or '') or 'нет'}"
    )
    for a in got["attachments"]:
        print(f"  вложение: {a['name']} ({a['size']} байт)")
    print("\n" + dm.html_to_text(dm.split_body(d.get("body") or "")[1])[:2000])


def cmd_reload(args):
    print(
        f"дополнение {call('reload')['reloading']} перезапускается; через несколько секунд: tb_draft.py status"
    )


def local_time(iso):
    return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()


def folder_label(folder):
    """Путь папки из API (IMAP modified UTF-7) человеческим текстом: «INBOX/мне»."""
    if not folder:
        return "?"
    path = folder.get("path") or folder.get("name") or ""
    return dm.imap_utf7_decode(path).strip("/") or folder.get("name") or "?"


def cmd_folders(args):
    for f in sorted(
        call("folders", identity=args.identity, allAccounts=args.all_accounts), key=folder_label
    ):
        print(f"{f.get('total') or 0:>6} | {f.get('unread') or 0:>5} | {folder_label(f)}")


def cmd_refresh(args):
    ids = None
    if args.folder:
        fl = call("folders", identity=args.identity, allAccounts=args.all_accounts)
        ids = [f["id"] for f in fl if args.folder.lower() in folder_label(f).lower()]
        if not ids:
            raise BridgeError(f"папка «{args.folder}» не найдена: см. tb_draft.py folders")
    res = call("refresh", timeout=900, identity=args.identity, allAccounts=args.all_accounts, folderIds=ids)
    ok = [r for r in res if not r.get("error") and not r.get("skipped")]
    print(
        f"обновлено папок: {len(ok)}, пропущено (не выбираются): {sum(1 for r in res if r.get('skipped'))}"
    )
    for r in res:
        if r.get("error"):
            print(f"  ошибка: {r['id']}: {r['error']}")


def cmd_recent(args):
    got = call(
        "recent",
        timeout=900,
        identity=args.identity,
        allAccounts=args.all_accounts,
        hours=args.hours,
        refresh=not args.no_refresh,
    )

    # Exchange отдаёт по IMAP папки календаря и контактов заглушками «Не удалось получить … IMAP4»
    # с Message-ID вида md5:… и датой выборки — это не письма.
    def stub(m):
        return (m["headerMessageId"] or "").startswith("md5:")

    shown = [m for m in got["messages"] if args.with_stubs or not stub(m)]
    for m in shown:
        mark = " " if m.get("read") else "*"
        print(
            f"{local_time(m['date']):%d.%m %H:%M} {mark}| {folder_label(m.get('folder'))} | {(m['author'] or '')[:45]} | "
            f"{m['subject']} | {m['headerMessageId']}"
        )
    note = "без обновления папок" if args.no_refresh else f"обновлено папок: {got['refreshed']}"
    hidden = len(got["messages"]) - len(shown)
    print(
        f"— писем за {args.hours:g} ч: {len(shown)} ({note}; * — не прочитано"
        + (f"; скрыто заглушек Exchange: {hidden}, показать: --with-stubs" if hidden else "")
        + ")"
    )
    for r in got["failed"]:
        word = "не дождался ответа сервера" if "TIMEOUT" in r["error"] else r["error"]
        print(f"  папка {r['id']}: {word} — данные по ней могут отставать, повторить: tb_draft.py refresh")


def cmd_mail(args):
    ref = args.ref.strip()
    if ref.isdigit():
        header, raw = raw_of(int(ref))
    else:
        hits = call("find", headerMessageId=ref.strip("<>"))
        if not hits:
            raise BridgeError(f"письмо {ref} не найдено: tb_draft.py refresh, затем снова")
        hits.sort(key=lambda h: "trash" in (h["folder"].get("specialUse") or []))
        header, raw = raw_of(hits[0]["id"])
    msg = dm.parse(raw)
    when = msg["Date"] and dm.parsedate_to_datetime(str(msg["Date"])).astimezone()
    print(f"папка: {folder_label(header.get('folder'))} | id={header['id']}")
    print(f"дата: {when:%d.%m.%Y %H:%M}" if when else "дата: ?")
    for name, label in (
        ("From", "от"),
        ("To", "кому"),
        ("Cc", "копия"),
        ("Reply-To", "ответ на"),
        ("Subject", "тема"),
    ):
        if msg[name]:
            print(f"{label}: {msg[name]}")
    print(f"Message-ID: {msg['Message-ID']}")
    parts = dm.attachment_parts(msg)
    saved = []
    for p in parts:
        name = p.get_filename() or (
            "message.eml" if p.get_content_type() == "message/rfc822" else "attachment.bin"
        )
        data = (
            p.get_payload(decode=True)
            if p.get_content_type() != "message/rfc822"
            else p.get_payload()[0].as_bytes()
        )
        print(f"вложение: {name} ({p.get_content_type()}, {len(data or b'')} байт)")
        if args.save:
            os.makedirs(args.save, exist_ok=True)
            base, ext = os.path.splitext(os.path.basename(name))
            path, n = os.path.join(args.save, base + ext), 1
            while os.path.exists(path):
                n += 1
                path = os.path.join(args.save, f"{base} ({n}){ext}")
            with open(path, "xb") as out:
                out.write(data or b"")
            saved.append(path)
    for path in saved:
        print(f"  сохранено: {path}")
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        text = body.get_content()
        if body.get_content_type() == "text/html":
            text = dm.html_to_text(text)
    print("\n" + (text[: args.chars] if args.chars else text).strip())


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="tb_draft.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--identity", help="адрес учётки (по умолчанию — учётка по умолчанию)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    for name in ("new", "reply", "edit", "window"):
        s = sub.add_parser(name)
        if name == "reply":
            s.add_argument("message_id")
        if name == "edit":
            s.add_argument("draft")
        if name == "window":
            s.add_argument("tab", type=int)
        s.add_argument("--body", required=name in ("new", "reply"))
        s.add_argument("--attach", action="append", default=[])
        s.add_argument("--lang", choices=["ru", "en"])
        s.add_argument("--sig", default="auto" if name in ("new", "reply") else None)
        if name in ("new", "edit"):
            s.add_argument("--to", action="append", required=name == "new")
            s.add_argument("--cc", action="append")
            s.add_argument("--subject", required=name == "new")
        if name == "new":
            s.add_argument("--bcc", action="append")
        if name == "reply":
            s.add_argument("--sender-only", action="store_true")
            s.add_argument("--no-quote", action="store_true")
        if name == "window":
            s.add_argument("--save", action="store_true", help="сохранить окно в черновики")
    s = sub.add_parser("drafts")
    s.add_argument("n", nargs="?", type=int, default=20)
    s = sub.add_parser("show")
    s.add_argument("draft")
    s.add_argument("chars", nargs="?", type=int, default=3000)
    sub.add_parser("windows")
    s = sub.add_parser("recent")
    s.add_argument("hours", nargs="?", type=float, default=24)
    s.add_argument("--no-refresh", action="store_true", help="не обновлять папки с сервера перед выборкой")
    s.add_argument(
        "--with-stubs", action="store_true", help="показывать заглушки Exchange из календаря и контактов"
    )
    s = sub.add_parser("mail")
    s.add_argument("ref", help="Message-ID (со скобками или без) или id из recent")
    s.add_argument("--save", help="папка, куда сохранить вложения")
    s.add_argument("--chars", type=int, default=0, help="обрезать текст до N символов")
    sub.add_parser("folders")
    s = sub.add_parser("refresh")
    s.add_argument("folder", nargs="?", help="часть имени или пути папки; без него — все папки")
    sub.add_parser("reload", help="перезапустить дополнение после замены XPI в профиле")
    for name in ("recent", "folders", "refresh"):
        sub.choices[name].add_argument("--all-accounts", action="store_true")
    args = p.parse_args(argv)
    if not hasattr(args, "all_accounts"):
        args.all_accounts = False
    if getattr(args, "to", None) and args.cmd == "edit":
        args.to = ", ".join(args.to)
    if getattr(args, "cc", None) and args.cmd == "edit":
        args.cc = ", ".join(args.cc)
    try:
        globals()["cmd_" + args.cmd](args)
    except (BridgeError, dm.DraftError) as e:
        sys.exit(f"tb_draft: {e}")


if __name__ == "__main__":
    main()
