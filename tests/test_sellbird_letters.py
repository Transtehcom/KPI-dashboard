"""Sellbird drafts. No mailbox, remote CRM or production workspace is used here."""
import sqlite3
import unittest

from app import common, sellbird_letters as letters


def template(**changes):
    return dict({"name": "Поставка", "mode": "fixed", "subject": "Сотрудничество",
                 "body": "Добрый день!\n\nТекст без изменений.", "document": "", "intro": "",
                 "scope": "personal"}, **changes)


class LetterTests(unittest.TestCase):
    def setUp(self):
        self.db = common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.alice, self.bob = "a"*32, "b"*32

    def test_scoped_library_and_manager_rights_do_not_leak_private_templates(self):
        db = self.db
        mine = letters.save(db, self.alice, False, template())
        with self.assertRaises(letters.LetterError):
            letters.save(db, self.alice, False, template(scope="common"))
        shared = letters.save(db, self.bob, True, template(scope="common"))
        self.assertEqual({t["id"] for t in letters.library(db, self.alice)}, {mine["id"], shared["id"]})
        self.assertEqual([t["id"] for t in letters.library(db, self.bob)], [shared["id"]])
        self.assertNotIn(self.alice, str(mine))
        for owner, manager, row in ((self.bob, True, mine), (self.alice, False, shared)):
            with self.assertRaises(letters.LetterError):
                letters.save(db, owner, manager, dict(row, name="Подмена"))
            with self.assertRaises(letters.LetterError):
                letters.remove(db, owner, manager, row["id"], row["revision"])
        changed = letters.save(db, self.alice, False, dict(mine, name="Поставка 2"))
        self.assertEqual(changed["name"], "Поставка 2")
        with self.assertRaises(letters.LetterError):
            letters.save(db, self.alice, False, dict(mine, body="Устарело"))
        with self.assertRaises(letters.LetterError):
            letters.remove(db, self.alice, False, mine["id"], mine["revision"])
        letters.remove(db, self.alice, False, changed["id"], changed["revision"])
        self.assertEqual(letters.library(db, self.alice), [shared])

    def test_fixed_text_is_literal_and_fields_are_substituted_once(self):
        text = "Добрый день, {{имя}}!\n\n  Две строки. {{компания}}"
        recipient = {"имя": "Ирина", "компания": "{{имя}} и К", "отправитель": "Иван"}
        fixed = letters.render(template(body=text), recipient)
        self.assertEqual(fixed["body"], text)
        filled = letters.render(template(mode="fields", subject="Для {{ компания }}", body=text,
                                         document="494", intro="От {{отправитель}}"), recipient)
        self.assertEqual(filled, dict(subject="Для {{имя}} и К",
                         body="Добрый день, Ирина!\n\n  Две строки. {{имя}} и К",
                         document="494", intro="От Иван"))
        for bad in ["{{имя}}","{{тайна}}","{{имя","имя}}"]:
            with self.subTest(bad=bad), self.assertRaises(letters.LetterError):
                letters.render(template(mode="fields", body=bad), {})

    def test_presets_cannot_replace_fixed_pdf_text_and_free_forms_require_it(self):
        for form in ["490", "492", "493"]:
            self.assertEqual(letters.render(template(document=form), {})["intro"], "")
            with self.assertRaises(letters.LetterError):
                letters.render(template(document=form, intro="Нельзя"), {})
        for form in ["491","494"]:
            with self.assertRaises(letters.LetterError):
                letters.render(template(document=form), {})
        for change in ({"subject":"Тема\r\nСкрытая строка"}, {"body":" "}, {"mode":"send"},
                       {"document":"999"}, {"subject":"x"*251}, {"body":"x"*30001}):
            with self.subTest(change=change), self.assertRaises(letters.LetterError):
                letters.render(template(**change), {})

    def test_personalized_brief_only_contains_business_context(self):
        recipient={"компания":"Тестовый завод", "имя":"Мария", "должность":"Снабжение",
                   "почта":"private@example.test", "комментарий":"внутренняя запись"}
        spec=template(mode="codex",subject="",body="Запросить спецификацию")
        brief=letters.brief(spec, recipient)
        self.assertIn("Тестовый завод",brief)
        self.assertIn("Запросить спецификацию",brief)
        for word in ("Мария","private@","внутренняя запись"):
            self.assertNotIn(word,brief)
        with self.assertRaises(letters.LetterError):
            letters.brief(dict(spec,body="Свяжись с a@example.test"),recipient)
        with self.assertRaises(letters.LetterError):
            letters.brief(template(),recipient)

    def test_recipient_deduplication_does_not_merge_different_letters(self):
        msg=letters.render(template(),{})
        key=letters.fingerprint("Customer@example.test",msg)
        self.assertEqual(letters.fingerprint("customer@EXAMPLE.TEST",msg),key)
        self.assertNotEqual(letters.fingerprint("b@example.test",msg),key)
        self.assertNotEqual(letters.fingerprint("customer@example.test",dict(msg,body="Изменено")),key)
        with self.assertRaises(letters.LetterError):
            letters.fingerprint("x@example.test, y@example.test",msg)

    def test_batch_previews_are_independent_and_cannot_dispatch(self):
        spec = template(mode="fields", body="Здравствуйте, {{имя}}!\nКомпания {{компания}}.",
                        subject="От {{отправитель}}")
        rows=[{"email":"a@example.test","company":"Завод","first":"Анна","sender":"Подмена"},
              {"email":"b@example.test","company":"Завод 2"},
              {"email":"A@example.test","company":"Завод 3","first":"Анна"},
              {"email":"c@example.test","company":"Завод 4","first":"Иван"}]
        out=letters.preview(spec,rows,"Автор")
        self.assertEqual(len(out),4)
        self.assertEqual(out[0]["body"],"Здравствуйте, Анна!\nКомпания Завод.")
        self.assertEqual(out[3]["body"],"Здравствуйте, Иван!\nКомпания Завод 4.")
        self.assertEqual(out[3]["subject"],"От Автор")
        self.assertIn("имя",out[1]["error"])
        self.assertIn("повтор",out[2]["error"].lower())
        self.assertTrue(all("body" not in out[i] for i in [1,2]))
        with self.assertRaises(letters.LetterError):
            letters.preview(spec,rows*26,"Автор")

    def test_batch_validation_rejects_repeated_or_malformed_rows_and_reserved_controls(self):
        entry=dict(email="one@example.test",company="Тест",**letters.render(template(),{}))
        result=letters.prepared([entry])
        self.assertEqual(result[0]["email"],entry["email"])
        self.assertEqual(result[0]["body"],entry["body"])
        self.assertNotIn("status",result[0])
        for rows in ([entry,dict(entry,email="ONE@example.test")],
                     [dict(entry,status="approved")],[dict(entry,approve=True)],
                     [dict(entry,subject="")],[dict(entry,document="494")],
                     [dict(entry,document="490",intro="Не подходит")],[],None):
            with self.subTest(rows=rows), self.assertRaises(letters.LetterError):
                letters.prepared(rows)

    def test_codex_pdf_instruction_is_opt_in_for_the_two_author_forms_only(self):
        spec = template(mode="codex", body="Предложи расчёт",document="494",intro="Отдельный текст для PDF")
        contact = {"email":"one@example.test","company":"Завод"}
        row=letters.preview(spec,[contact],"Автор")[0]
        self.assertNotIn("pdfBrief",row)
        self.assertNotIn("Отдельный текст",row["brief"])
        with_doc=dict(spec,generateIntro=True)
        saved=letters.save(self.db,self.alice,False,with_doc)
        self.assertIs(saved["generateIntro"],True)
        row=letters.preview(saved,[contact],"Автор")[0]
        self.assertEqual(row["pdfBrief"],spec["intro"])
        self.assertNotIn(contact["email"],row["brief"])
        self.assertEqual(row["intro"],"")
        for change in (dict(document="490",intro=""), dict(mode="fixed"), dict(intro="me@example.test")):
            with self.assertRaises(letters.LetterError):
                letters.save(self.db,self.alice,False,dict(with_doc,**change))
