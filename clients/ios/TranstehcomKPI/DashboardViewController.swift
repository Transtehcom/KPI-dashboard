import UIKit
import WebKit

final class DashboardViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private static let home = URL(string: "https://kpi.transtehcom.ru:8443/")!
    private let web = WKWebView()
    private var backObservation: NSKeyValueObservation?
    private var downloads: [ObjectIdentifier: URL] = [:]

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Транстехком KPI"
        view.backgroundColor = .systemBackground
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true
        web.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(web)
        let safe = view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            web.leadingAnchor.constraint(equalTo: safe.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: safe.trailingAnchor),
            web.topAnchor.constraint(equalTo: safe.topAnchor),
            web.bottomAnchor.constraint(equalTo: safe.bottomAnchor)
        ])

        let back = UIBarButtonItem(image: UIImage(systemName: "chevron.backward"),
                                   style: .plain, target: self, action: #selector(goBack))
        back.accessibilityLabel = "Назад"
        navigationItem.leftBarButtonItem = back
        backObservation = web.observe(\.canGoBack, options: [.initial, .new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.navigationItem.leftBarButtonItem?.isEnabled = self.web.canGoBack
            }
        }
        navigationItem.rightBarButtonItem = UIBarButtonItem(barButtonSystemItem: .refresh,
                                                           target: self, action: #selector(reloadDashboard))
        web.load(URLRequest(url: Self.home))
    }

    @objc private func goBack() { web.goBack() }

    @objc private func reloadDashboard() {
        if web.url == nil { web.load(URLRequest(url: Self.home)) }
        else { web.reload() }
    }

    private func isDashboard(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "https" && url.host?.lowercased() == Self.home.host
            && url.port == Self.home.port && url.user == nil && url.password == nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        let scheme = url.scheme?.lowercased() ?? ""
        let dashboardBlob = scheme == "blob" && URL(string: String(url.absoluteString.dropFirst(5))).map(isDashboard) == true
        if isDashboard(url) || dashboardBlob {
            decisionHandler(action.shouldPerformDownload ? .download : .allow)
        } else {
            decisionHandler(.cancel)
            if action.navigationType == .linkActivated && ["https", "http", "tel", "mailto"].contains(scheme) {
                UIApplication.shared.open(url)
            }
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if action.targetFrame == nil, let url = action.request.url, isDashboard(url) { webView.load(action.request) }
        return nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping @MainActor @Sendable (WKNavigationResponsePolicy) -> Void) {
        let response = navigationResponse.response as? HTTPURLResponse
        let disposition = response?.value(forHTTPHeaderField: "Content-Disposition")?.lowercased() ?? ""
        decisionHandler(disposition.hasPrefix("attachment") || !navigationResponse.canShowMIMEType ? .download : .allow)
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping @MainActor @Sendable (WKPermissionDecision) -> Void) {
        let trusted = origin.protocol == "https" && origin.host.lowercased() == Self.home.host && origin.port == Self.home.port
        decisionHandler(trusted && type == .microphone ? .prompt : .deny)
    }

    private func showError(_ title: String, _ error: Error, retry: Bool = false) {
        guard presentedViewController == nil, viewIfLoaded?.window != nil else { return }
        let alert = UIAlertController(title: title, message: error.localizedDescription, preferredStyle: .alert)
        if retry {
            alert.addAction(UIAlertAction(title: "Повторить", style: .default) { [weak self] _ in self?.reloadDashboard() })
        }
        alert.addAction(UIAlertAction(title: "Закрыть", style: .cancel))
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let issue = error as NSError
        if issue.domain == NSURLErrorDomain && issue.code == NSURLErrorCancelled { return }
        if issue.domain == "WebKitErrorDomain" && issue.code == 102 { return } // navigation became a download
        showError("Не удалось открыть дашборд", error, retry: true)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { reloadDashboard() }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor @Sendable () -> Void) {
        guard presentedViewController == nil, viewIfLoaded?.window != nil else { completionHandler(); return }
        let alert = UIAlertController(title: title, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "ОК", style: .default) { _ in completionHandler() })
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor @Sendable (Bool) -> Void) {
        guard presentedViewController == nil, viewIfLoaded?.window != nil else { completionHandler(false); return }
        let alert = UIAlertController(title: title, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "Отмена", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "ОК", style: .default) { _ in completionHandler(true) })
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor @Sendable (String?) -> Void) {
        guard presentedViewController == nil, viewIfLoaded?.window != nil else { completionHandler(nil); return }
        let alert = UIAlertController(title: title, message: prompt, preferredStyle: .alert)
        alert.addTextField { $0.text = defaultText }
        alert.addAction(UIAlertAction(title: "Отмена", style: .cancel) { _ in completionHandler(nil) })
        alert.addAction(UIAlertAction(title: "ОК", style: .default) { [weak alert] _ in completionHandler(alert?.textFields?.first?.text) })
        present(alert, animated: true)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping @MainActor @Sendable (URL?) -> Void) {
        do {
            let files = FileManager.default
            let documents = try files.url(for: .documentDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
            var folder = documents.appendingPathComponent("Загрузки", isDirectory: true)
            try files.createDirectory(at: folder, withIntermediateDirectories: true)
            var attributes = URLResourceValues()
            attributes.isExcludedFromBackup = true
            try folder.setResourceValues(attributes)
            let component = (suggestedFilename as NSString).lastPathComponent
            let name = component.isEmpty || component.hasPrefix(".") || component == "/" ? "Файл" : component
            let original = folder.appendingPathComponent(name)
            var url = original
            var number = 2
            while files.fileExists(atPath: url.path) || downloads.values.contains(url) {
                let stem = original.deletingPathExtension().lastPathComponent
                url = folder.appendingPathComponent("\(stem) (\(number))")
                if !original.pathExtension.isEmpty { url.appendPathExtension(original.pathExtension) }
                number += 1
            }
            downloads[ObjectIdentifier(download)] = url
            completionHandler(url)
        } catch {
            completionHandler(nil)
            showError("Не удалось сохранить файл", error)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let url = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        UIAccessibility.post(notification: .announcement, argument: "Файл сохранён в папке «Загрузки»")
        guard presentedViewController == nil, viewIfLoaded?.window != nil else { return }
        let share = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        share.popoverPresentationController?.barButtonItem = navigationItem.rightBarButtonItem
        present(share, animated: true)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloads.removeValue(forKey: ObjectIdentifier(download))
        if (error as NSError).code != NSURLErrorCancelled { showError("Не удалось скачать файл", error) }
    }
}
