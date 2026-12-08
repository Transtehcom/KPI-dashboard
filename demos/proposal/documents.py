import pymupdf

from catalog import rub, spec_table, total


def build_pdf(offer, drawing=False):
    with pymupdf.open() as document:
        page = document.new_page()
        if drawing:
            title = "Схема площадки П-1"
            body = "<p>Вид сверху. Размеры в миллиметрах. Учебная схема для обсуждения.</p>"
            frame = pymupdf.Rect(100, 300, 490, 495)
            page.draw_rect(frame, color=(0.12, 0.26, 0.4), width=2)
            for x in range(115, 490, 15):
                page.draw_line((x, 300), (x, 495), color=(0.65, 0.72, 0.76))
            for y in range(315, 495, 15):
                page.draw_line((100, y), (490, y), color=(0.65, 0.72, 0.76))
            page.insert_text((270, 287), "3000")
            page.insert_text((65, 400), "1500")
        else:
            title = offer["project"]
            body = (spec_table(offer) + f"<h2>Итого {rub(total(offer))}</h2>"
                    f"<p>В том числе НДС {offer['vat']}%. Срок изготовления: {offer['days']} календарных дней с аванса.</p>"
                    f"<p>{offer['terms']}. {offer['delivery']}</p>")
        html = (f"<p>ТРАНСТЕХКОМ · УЧЕБНЫЙ ОБРАЗЕЦ</p><h1>{title}</h1>"
                f"<p>КП {offer['reference']} · Редакция {offer['revision']}</p>"
                f"<p>{offer['customer']} · {offer['site']}</p>{body}")
        page.insert_htmlbox(page.rect + (42, 42, -42, -42), html,
                            css="body{font-family:sans-serif;color:#142d41} td,th{padding:7px;border-bottom:1px solid #ccc} table{width:100%}")
        return document.tobytes(deflate=True)
