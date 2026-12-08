"""Exercise the manager/customer journey against a fresh temporary database."""
import json
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler

import pymupdf
from server import Handler, ThreadingHTTPServer, database, initialize


class ProposalJourney(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stand.sqlite"
            initialize(path)
            manager, customer = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
            m, c = [f"http://127.0.0.1:{s.server_port}" for s in (manager, customer)]
            manager.customer_url = c
            for server in (manager, customer):
                server.manager = server is manager
                server.db_path = path
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)

            def request(url, form=None):
                data = None if form is None else urlencode(form).encode()
                with build_opener(ProxyHandler({})).open(url, data, timeout=10) as response:
                    return response.read()

            def submit(source, target, fields):
                key = re.search(rb'name="form_key" value="([a-f0-9]+)"', request(source))[1].decode()
                return request(target, dict(fields, form_key=key))

            self.assertIn("Редакция 1", request(m + "/preview?rev=1").decode())
            request(m + "/preview/1/spec")
            with database(path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: submit(m + "/preview/1", m + "/publish/1", {}), range(2)))
            url = re.search(c + r"/p/[\w-]+", results[0].decode())[0]
            self.assertIn("614 000", request(url).decode())
            self.assertIn("3000 × 1500", request(url + "/spec").decode())
            for kind, expected in (("drawing", "3000"), ("pdf", "614 000")):
                with pymupdf.open(stream=request(url + "/" + kind), filetype="pdf") as doc:
                    self.assertIn(expected, doc[0].get_text().replace("\xa0", " "))
            submit(url, url + "/question", {"topic": "Срок поставки", "message": "Возможна поставка <30 дней?"})
            submit(m + "/preview/2", m + "/publish/2", {})
            self.assertIn("614 000", request(url).decode())
            timeline = request(m).decode()
            self.assertIn("Возможна поставка &lt;30 дней?", timeline)
            with database(path) as db:
                rows = db.execute("SELECT snapshot FROM versions ORDER BY revision").fetchall()
                self.assertEqual([json.loads(r[0])["days"] for r in rows], [35, 28])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='page'").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='published'").fetchone()[0], 2)
            for invalid in (c + "/", c + "/preview/1", c + "/p/unknown", url.replace(c, m)):
                with self.assertRaises(HTTPError) as err:
                    request(invalid)
                self.assertEqual(err.exception.code, 404)
                err.exception.close()


if __name__ == "__main__":
    unittest.main()
