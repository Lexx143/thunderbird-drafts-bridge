"""Unit-тесты сборки и правки черновиков: python3 -m unittest discover -s tests"""

import base64
import json
import re
import sys
import tempfile
import unittest
from email.header import decode_header, make_header
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import draftmime as dm  # noqa: E402

SEED = json.loads((ROOT / "tests/fixtures/seed.json").read_text())
IDENTITY = {"id": "id9", "email": "tester@example.com", "name": "Тест Тестов"}


def doc_with(text, sig_id="full", quote=True):
    sig = dm.signature_block(next(s for s in SEED["signatures"] if s["id"] == sig_id))
    q = (
        '<div class="moz-cite-prefix">x wrote:<br></div><blockquote type="cite"><div class="moz-signature">old</div></blockquote>'
        if quote
        else ""
    )
    return dm.document(f"<p>{text}</p>\n{sig}\n{q}")


class Html(unittest.TestCase):
    def test_split_and_replace_text(self):
        doc = doc_with("old text")
        self.assertIn("old text", dm.split_body(doc)[1])
        new = dm.replace_text(doc, "<p>new text</p>")
        self.assertNotIn("old text", new)
        self.assertEqual(dm.current_signature(new), "full")
        self.assertIn('<blockquote type="cite">', new)

    def test_swap_signature_keeps_quote(self):
        doc = dm.set_signature(doc_with("hello"), dm.signature_block(dm.pick_signature(SEED, "new", "en")))
        self.assertEqual(dm.current_signature(doc), "english")
        self.assertEqual(doc.count("moz-signature"), 2)  # new one plus the quoted one
        self.assertLess(doc.index("english"), doc.index("<blockquote"))

    def test_insert_signature_when_missing(self):
        doc = dm.document("<p>no sig</p>")
        self.assertEqual(
            dm.current_signature(dm.set_signature(doc, dm.signature_block(SEED["signatures"][1]))), "short"
        )

    def test_pick(self):
        self.assertEqual(dm.pick_signature(SEED, "reply", "ru")["id"], "short")
        self.assertEqual(dm.pick_signature(SEED, "new", "ru")["id"], "full")
        self.assertEqual(dm.pick_signature(SEED, "reply", "en")["id"], "english")
        self.assertEqual(dm.pick_signature(SEED, "new", "ru", "English")["id"], "english")
        self.assertIsNone(dm.pick_signature(SEED, "new", "ru", "none"))
        with self.assertRaises(dm.DraftError):
            dm.pick_signature(SEED, "new", "ru", "missing")

    def test_imap_utf7(self):
        self.assertEqual(dm.imap_utf7_decode("INBOX/&BDwEPQQ1-"), "INBOX/мне")
        self.assertEqual(dm.imap_utf7_decode("&BB4EQgQ,BEAEMAQyBDsENQQ9BD0ESwQ1-"), "Отправленные")
        self.assertEqual(dm.imap_utf7_decode("A&-B"), "A&B")

    def test_lang(self):
        self.assertEqual(dm.detect_lang('<p class="x">Hello</p>'), "en")
        self.assertEqual(dm.detect_lang("<p>Привет</p>"), "ru")


class Mime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.att = Path(self.tmp.name, "Смета на работы v2.xlsx")
        self.att.write_bytes(b"PK\x03\x04 fake")

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_roundtrip(self):
        headers = dm.base_headers(IDENTITY, ["a@example.com"], ["b@example.com"], [], "Тема письма", "ru")
        raw = dm.build(
            headers,
            doc_with("Текст", quote=False),
            "example.com",
            attachments=[dm.file_part(str(self.att))],
        )
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"data:image", raw)
        info = dm.summary(raw)
        self.assertEqual(info["subject"], "Тема письма")
        self.assertEqual(info["signature"], "full")
        self.assertEqual(info["inline_images"], 1)
        self.assertEqual(info["attachments"][0][0], self.att.name)
        self.assertEqual(info["identity"], "id9")
        msg = dm.parse(raw)
        self.assertEqual(msg.get_content_type(), "multipart/mixed")
        self.assertEqual(msg["X-Mozilla-Draft-Info"].split(";")[0], "internal/draft")
        self.assertEqual(msg["Content-Language"], "ru")

    def test_rebuild_keeps_attached_message_and_prunes_images(self):
        inner = dm.build(
            dm.base_headers(IDENTITY, ["x@example.com"], subject="inner"),
            dm.document("<p>inner</p>"),
            "example.com",
        )
        part = dm.parse(inner)
        from email import policy
        from email.message import EmailMessage

        wrapper = EmailMessage(policy=policy.default)
        wrapper.set_content(part, disposition="attachment", filename="inner.eml")
        headers = dm.base_headers(IDENTITY, ["a@example.com"], subject="outer", lang="en")
        raw = dm.build(
            headers, doc_with("Hi", "english", quote=False), "example.com", attachments=[wrapper]
        )
        new = dm.rebuild(
            raw,
            IDENTITY,
            lambda d: dm.set_signature(d, dm.signature_block(SEED["signatures"][1])),
            [str(self.att)],
        )
        info = dm.summary(new)
        self.assertEqual(info["signature"], "short")
        self.assertEqual(info["inline_images"], 0)
        self.assertEqual(
            [a[1] for a in info["attachments"]],
            ["message/rfc822", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
        )
        self.assertNotEqual(dm.parse(new)["Message-ID"], dm.parse(raw)["Message-ID"])
        self.assertEqual(info["subject"], "outer")

    def test_reply_headers(self):
        raw = (
            b"From: A <a@example.org>\r\nTo: Me <tester@example.com>, P <p@example.net>\r\nCc: C <c@example.org>\r\n"
            b"Subject: RE: Re: Status\r\nMessage-ID: <m1@example.org>\r\nReferences: <m0@example.org>\r\n"
            b"Date: Wed, 11 Nov 2026 10:00:00 +0500\r\n\r\nbody\r\n"
        )
        to, cc, subject, extra = dm.reply_headers(dm.parse(raw), ["tester@example.com"])
        self.assertEqual(subject, "Re: Status")
        self.assertTrue(any("a@example.org" in t for t in to) and any("p@example.net" in t for t in to))
        self.assertEqual(len(cc), 1)
        self.assertEqual(dict(extra)["References"], "<m0@example.org> <m1@example.org>")
        quote = dm.quote_block(dm.parse(raw), "ru")
        self.assertIn("A пишет:", quote)
        self.assertIn("moz-quote-pre", quote)


SUBJECTS = json.loads((ROOT / "tests/fixtures/subjects.json").read_text(encoding="utf-8"))
EW = re.compile(r"=\?([^?]+)\?([bBqQ])\?([^?]*)\?=")


def header_lines(raw, name):
    """Строки заголовка name в сыром письме как есть: первая и строки продолжения."""
    head = raw.split(b"\r\n\r\n", 1)[0].decode("ascii").split("\r\n")
    start = next(i for i, line in enumerate(head) if line.lower().startswith(name.lower() + ":"))
    lines = [head[start]]
    for line in head[start + 1 :]:
        if line[:1] not in (" ", "\t"):
            break
        lines.append(line)
    return lines


def strict_rfc2047(value):
    """Независимый от email разбор по RFC 2047: только encoded-word через пробелы или только ASCII.

    Пробелы между соседними encoded-word выбрасываются (п. 6.2); каждое слово — целые символы UTF-8.
    """
    if "=?" not in value:
        return value
    if EW.sub("", value).strip(" \t"):
        raise AssertionError(f"в закодированной теме есть текст вне encoded-word: {value!r}")
    out = []
    for charset, enc, data in EW.findall(value):
        assert charset.upper() == "UTF-8" and enc.upper() == "B", (charset, enc)
        out.append(base64.b64decode(data, validate=True).decode("utf-8"))  # strict: не режет символ
    return "".join(out)


class Subject(unittest.TestCase):
    """Тема туда и обратно без изменений: пробел на границе encoded-word не теряется."""

    def roundtrip(self, subject):
        headers = dm.base_headers(IDENTITY, ["a@example.com"], subject=subject)
        raw = dm.build(headers, doc_with("Текст", quote=False), "example.com")
        lines = header_lines(raw, "Subject")
        for i, line in enumerate(lines):
            self.assertLessEqual(len(line), 78, (subject, line))
            self.assertTrue(i == 0 or line.strip(), f"строка из одних пробелов: {lines}")
        for word in EW.finditer(" ".join(lines)):
            self.assertLessEqual(len(word.group(0)), 75, word.group(0))
        value = "".join(lines)[len("Subject:") :].lstrip(" ")  # раскладка строк продолжения по RFC 5322
        self.assertEqual(strict_rfc2047(value), subject, lines)
        self.assertEqual(str(make_header(decode_header(value))), subject, lines)
        self.assertEqual(dm.summary(raw)["subject"], subject, lines)
        return raw, lines

    def test_fixture_subjects(self):
        for subject in SUBJECTS:
            with self.subTest(subject=subject):
                raw, lines = self.roundtrip(subject)
                self.assertGreater(
                    len(lines), 1, "тема должна переноситься: иначе граница слов не проверяется"
                )

    def test_incident_subject_keeps_space(self):
        raw, lines = self.roundtrip("Тест «Пример» — отчёты к игре за январь 2000")
        words = [base64.b64decode(d).decode() for _, _, d in EW.findall(" ".join(lines))]
        self.assertEqual(words, ["Тест «Пример» — отчёты", " к игре за январь 2000"])

    def test_short_words_at_every_boundary(self):
        # Сдвиг на один символ за шаг: «к», «в», «и» и пробелы вокруг них проходят через каждую позицию
        # на границе первого и второго encoded-word.
        tail = "отчёты к игре и акт в банк к оплате и в архив к декабрю и в январе"
        edges = set()
        for n in range(48):
            subject = "Тест " + "Б" * n + " " + tail
            with self.subTest(n=n):
                _, lines = self.roundtrip(subject)
                words = [base64.b64decode(d).decode() for _, _, d in EW.findall(" ".join(lines))]
                edges |= {(w[-1] == " ", nxt[0] == " ") for w, nxt in zip(words, words[1:])}
                edges |= {
                    ("short", w.rsplit(" ", 1)[-1])
                    for w in words[:-1]
                    if w.rsplit(" ", 1)[-1] in ("к", "в", "и")
                }
                edges |= {
                    ("short", nxt.split(" ", 1)[0])
                    for nxt in words[1:]
                    if nxt.split(" ", 1)[0] in ("к", "в", "и")
                }
        # Покрыты и пробел в конце слова, и пробел в начале следующего, и сами короткие слова на границе.
        self.assertTrue(
            {(True, False), (False, True), ("short", "к"), ("short", "в"), ("short", "и")} <= edges, edges
        )

    def test_ascii_subjects(self):
        _, lines = self.roundtrip("Project status")
        self.assertEqual(lines, ["Subject: Project status"])
        long = "A long ASCII subject that needs folding because it is longer than seventy-eight characters in total"
        _, lines = self.roundtrip(long)
        self.assertNotIn("=?", "".join(lines))
        self.assertGreater(len(lines), 1)
        self.roundtrip(
            "Double  spaces  and a long ASCII subject that is folded at spaces, not inside the words"
        )
        self.roundtrip(
            "Link https://example.com/" + "x" * 90 + " in subject"
        )  # слово длиннее строки — encoded-word
        self.roundtrip("Literal =?utf-8?b?0Lo=?= must stay text")
        self.roundtrip("  padded subject  ")
        self.roundtrip("Re: Ответ к письму Sample A и Sample B в части Project C к декабрю и в январе")

    def test_reply_to_folded_koi8_subject(self):
        # The second encoded word continues the last word of the first one.
        topic = "FW: Сводная таблица к занятию для группы De"
        encoded = base64.b64encode(topic.encode("koi8-r"))
        raw = (
            b"From: A <a@example.org>\r\nTo: tester@example.com\r\nSubject:\r\n"
            b"\t=?koi8-r?B?" + encoded + b"?=\r\n =?koi8-r?Q?mo_A?=\r\n"
            b"Message-ID: <m2@example.org>\r\n\r\nbody\r\n"
        )
        _, _, subject, _ = dm.reply_headers(dm.parse(raw), ["tester@example.com"])
        self.assertEqual(subject, "Re: " + topic + "mo A")
        self.roundtrip(subject)

    def test_newline_in_subject_rejected(self):
        with self.assertRaises(dm.DraftError):
            dm.build(
                dm.base_headers(IDENTITY, ["a@example.com"], subject="Тема\nвторая строка"),
                dm.document("<p>x</p>"),
                "example.com",
            )

    def test_rebuild_keeps_and_changes_subject(self):
        old, new = SUBJECTS[0], SUBJECTS[3]
        raw = dm.build(
            dm.base_headers(IDENTITY, ["a@example.com"], subject=old),
            doc_with("Текст", quote=False),
            "example.com",
        )
        kept = dm.rebuild(raw, IDENTITY, lambda d: dm.replace_text(d, "<p>Новый текст</p>"))
        self.assertEqual(dm.summary(kept)["subject"], old)

        def swap(hs):
            return [(n, new if n == "Subject" else v) for n, v in hs]

        changed = dm.rebuild(kept, IDENTITY, header_change=swap)
        self.assertEqual(dm.summary(changed)["subject"], new)
        self.assertEqual(
            strict_rfc2047("".join(header_lines(changed, "Subject"))[len("Subject:") :].lstrip()), new
        )


if __name__ == "__main__":
    unittest.main()
