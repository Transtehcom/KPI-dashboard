from html import escape

from catalog import rub, spec_table, total


def layout(title, area, content):
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · Транстехком</title>
<link rel="stylesheet" href="/style.css"></head><body>
<header><div class="wrap bar"><strong><i>ТТК</i> ТРАНСТЕХКОМ</strong><span>{area} · Тестовый стенд</span></div></header>
<main class="wrap">{content}</main></body></html>"""


def offer_page(o, base, preview, form_key, note=""):
    back = '<a href="/">← Карточка сделки</a>' if preview else ""
    number = o["revision"]
    hidden = f'<input type="hidden" name="form_key" value="{form_key}">'
    action = (f'<form method="post" action="/publish/{number}">{hidden}<button>Создать клиентскую ссылку</button></form>'
              if preview else '<a class="button" href="#question">Задать вопрос</a>')
    notice = f'<p class="notice" role="status">{escape(note)}</p>' if note else ""
    question = ('''<section id="question"><h2>Вопрос менеджеру</h2><form method="post" action="'''
                + base + '/question">' + hidden + '''<label>Тема<select name="topic"><option>Спецификация</option>
<option>Срок поставки</option><option>Условия оплаты</option><option>Другой вопрос</option></select></label>
<label>Ваш вопрос<textarea name="message" rows="3" maxlength="1500" required></textarea></label>
<button>Отправить вопрос</button></form></section>''' if not preview else "")
    spec_action = f'<a href="{base}/spec">Открыть подробную спецификацию →</a>'
    return layout("КП " + o["reference"], "Предпросмотр" if preview else "Коммерческое предложение", f"""
{back}{notice}<div class="hero"><div class="eyebrow">КП {o['reference']} &nbsp; / &nbsp; Редакция {number}</div>
<h1>{o['project']}</h1><p>{o['customer']} · {o['site']}</p><div class="tools">{action}
<a href="{base}/pdf">Скачать КП в PDF ↓</a></div></div>
<div class="metrics"><div><small>Стоимость с НДС {o['vat']}%</small><b>{rub(total(o))}</b></div>
<div><small>Изготовление с даты аванса</small><b>{o['days']} кал. дней</b></div>
<div><small>Ответственный менеджер</small><b>{o['manager']}</b></div></div>
<section><h2>Состав поставки</h2><div class="scroll">{spec_table(o)}</div>{spec_action}</section>
<section><h2>Условия поставки</h2><p>{o['delivery']}</p><p>Оплата: {o['terms']}.</p>
{'' if preview else '<a href="#question" data-topic="Срок поставки">Уточнить срок →</a>'}</section>
<section><h2>Материалы к предложению</h2><p><a href="{base}/drawing">Скачать схему площадки П-1 · PDF ↓</a></p>
<details><summary>Пример похожей поставки</summary><p>Учебный пример: две площадки обслуживания насосов с лестничными маршами и съёмными секциями ограждений.</p></details></section>
{question}<script>document.querySelector('[data-topic]')?.addEventListener('click',e=>{{document.querySelector('select').value=e.target.dataset.topic}})</script>""")


def specification(o, base, preview):
    link = "" if preview else f'<a class="button" href="{base}#question">Вопрос по спецификации</a>'
    return layout("Спецификация", "Спецификация", f'''
<a href="{base}">← Вернуться к КП</a><div class="hero"><div class="eyebrow">КП {o['reference']} / Редакция {o['revision']}</div>
<h1>Спецификация</h1><p>{o['project']} · {o['customer']}</p></div><section>
<div class="scroll">{spec_table(o)}</div><h2>Итого {rub(total(o))}</h2><p>Цены включают НДС {o['vat']}%.</p>
<p>П-1: настил 3000 × 1500 мм. ЛМ-1 и ОП-1 поставляются комплектно с площадками.</p>{link}</section>''')


def manager_page(versions, events, customer_url):
    links = []
    for v in versions:
        url = f"{customer_url}/p/{v['token']}"
        links.append(f'<li><strong>Редакция {v["revision"]}</strong><a target="_blank" rel="noopener" href="{url}">Открыть как заказчик ↗</a><input aria-label="Ссылка на редакцию {v["revision"]}" readonly value="{url}" onclick="this.select()"></li>')
    history = "".join(f'<li><small>{escape(e["at"])} · ред. {e["revision"]}</small>'
                      f'<strong>{escape(e["label"])}</strong><span>{escape(e["detail"])}</span></li>'
                      for e in events)
    return layout("Карточка сделки", "Рабочее место менеджера", f"""
<div class="hero"><div class="eyebrow">Учебная сделка ТК-024</div><h1>Площадки обслуживания</h1>
<p>Учебный завод «Север» · Ответственная Анна Соколова</p></div>
<section><h2>Подготовить предложение</h2><form action="/preview" class="inline">
<label>Согласованная редакция<select name="rev"><option value="1">Редакция 1 · 35 дней</option>
<option value="2">Редакция 2 · 28 дней</option></select></label><button>Проверить КП</button></form></section>
<section><h2>Клиентские ссылки</h2><ul>{''.join(links)}</ul>{'' if links else '<p>Откройте предпросмотр согласованной редакции, чтобы создать ссылку.</p>'}</section>
<section id="history"><div class="bar"><h2>История сделки</h2><a href="/">Обновить</a></div>
<p>Действия по ссылке относятся к редакции КП. Вопросы поступают менеджеру этой сделки.</p>
<ul>{history}</ul>{'' if history else '<p>Пока нет событий.</p>'}</section>
<script>
async function refreshHistory() {{
  if (document.hidden) return;
  try {{
    const response = await fetch('/', {{cache:'no-store'}});
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const updated = page.getElementById('history');
    if (updated) document.getElementById('history').replaceWith(updated);
  }} catch {{ /* The manual refresh link remains available when the stand is offline. */ }}
}}
document.addEventListener('visibilitychange', refreshHistory);
setInterval(refreshHistory, 10000);
</script>""")
