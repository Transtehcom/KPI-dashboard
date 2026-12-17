"""Serve only the prepared snapshot. The usual production entry point is independent."""
import os
from http.cookies import SimpleCookie
from pathlib import Path

from app.common import DB_PATH, load_config
from app.server import App, DashboardHTTPServer, Handler, JsonResponse

COOKIE = "ttk_preview_session"
READ = set("""bootstrap overview funnel call-funnel metrics kpi-records employee employee-trend calls
call-transcript calls-auto listen-log calendar staff suppliers workload money carriers carriers.xlsx supplier-directory
supplier-directory.xlsx personnel personnel/app.js personnel/version
operations operations/prices operations/document operations/price-comparison sync""".split())
LOCAL_EDITS = set("""login logout kpi-decision kpi-exclusion score month-score plan manual penalty
client-approval lead-approval logistics-cargo-assessment logistics-budget-inclusion workload-members money personnel""".split())


class PreviewApp(App):
    # A stale cache in a preview still represents the chosen snapshot.
    def refresh_money(self):
        return False

    refresh_suppliers = refresh_money
    refresh_supplier_directory = refresh_money


class PreviewHandler(Handler):
    def token(self):
        cookie = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        return cookie.value if cookie else None

    def send_json(self, obj, code=200, cookie=None):
        if cookie:
            cookie = cookie.replace("kpi_session=", COOKIE + "=", 1)
        return super().send_json(obj, code, cookie)

    def bitrix_app_response(self, method, url):
        return self.send_json({"error": "Внешние подключения отключены в тестовой копии"}, 403)

    def api_response(self, method, path, q):
        allowed = READ if method == "GET" else LOCAL_EDITS
        if path.removeprefix("/api/") not in allowed:
            return JsonResponse({"error": "Эта операция отключена в тестовой копии"}, 403)
        return super().api_response(method, path, q)


if __name__ == "__main__":
    if not load_config().get("preview") or not Path(DB_PATH).is_file():
        raise SystemExit("Prepare the preview and its snapshot before starting the server")
    PreviewHandler.app = PreviewApp()
    with DashboardHTTPServer((os.getenv("PREVIEW_HOST", "127.0.0.1"), int(os.getenv("PREVIEW_PORT", "18767"))),
                             PreviewHandler) as server:
        server.serve_forever()
