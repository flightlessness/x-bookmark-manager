import AppKit
import WebKit

// Only the exact loopback server announced by the child process belongs in the app.
enum LibraryRoute: Equatable {
    case library, browser, block

    static func route(_ url: URL, home: URL, clicked: Bool) -> Self {
        guard url.user == nil, url.password == nil else { return .block }
        if url.scheme == "http", url.host == "127.0.0.1", url.port == home.port {
            // Begin OAuth in the same browser that will receive the callback cookie.
            if url.path == "/connect" { return clicked ? .browser : .block }
            return .library
        }
        return clicked && url.scheme == "https" && url.host != nil ? .browser : .block
    }
}

@MainActor
final class LibraryWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private let home: URL
    private let zh: Bool
    private let onExit: () -> Void
    private let web: WKWebView
    private let window: NSWindow
    private let back = NSButton()
    private let forward = NSButton()
    private let status = NSTextField(labelWithString: "")
    private var failed = false

    init(home: URL, zh: Bool, trial: Bool, onExit: @escaping () -> Void) {
        self.home = home
        self.zh = zh
        self.onExit = onExit
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: .zero, configuration: config)
        let screen = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1280, height: 800)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: min(1150, screen.width * 0.92),
                                               height: min(820, screen.height * 0.88)),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        super.init()
        window.isReleasedWhenClosed = false
        window.title = zh ? (appName.hasSuffix(" Dev") ? "X 收藏管理器 · 开发版" : "X 收藏管理器") : appName
        window.delegate = self
        window.contentMinSize = NSSize(width: 680, height: 440)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true

        func icon(_ button: NSButton, _ symbol: String, _ label: String, _ action: Selector) -> NSButton {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: label)
            button.toolTip = label
            button.bezelStyle = .texturedRounded
            button.target = self
            button.action = action
            return button
        }
        back.isEnabled = false
        forward.isEnabled = false
        status.font = .systemFont(ofSize: 12, weight: .medium)
        status.textColor = trial ? .systemOrange : .secondaryLabelColor
        status.stringValue = trial ? (zh ? "临时体验 · 关闭后清空" : "Trial · Cleared on close")
                                  : (zh ? "本地收藏库" : "Local library")
        let exit = NSButton(title: zh ? "切换模式" : "Switch mode", target: self, action: #selector(leave))
        let bar = NSStackView(views: [
            icon(back, "chevron.left", zh ? "后退" : "Back", #selector(goBack)),
            icon(forward, "chevron.right", zh ? "前进" : "Forward", #selector(goForward)),
            icon(NSButton(), "house", zh ? "首页" : "Home", #selector(goHome)),
            icon(NSButton(), "arrow.clockwise", zh ? "刷新" : "Reload", #selector(reloadPage)),
            status, NSView(),
            icon(NSButton(), "safari", zh ? "在浏览器中打开首页" : "Open home in browser", #selector(browser)),
            exit
        ])
        bar.spacing = 8
        bar.alignment = .centerY
        let view = window.contentView!
        for item in [bar, web] as [NSView] {
            item.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(item)
        }
        NSLayoutConstraint.activate([
            bar.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 14),
            bar.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -14),
            bar.topAnchor.constraint(equalTo: view.topAnchor),
            bar.heightAnchor.constraint(equalToConstant: 48),
            web.topAnchor.constraint(equalTo: bar.bottomAnchor),
            web.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            web.bottomAnchor.constraint(equalTo: view.bottomAnchor)
        ])
        window.center()
        if !trial { window.setFrameAutosaveName("LocalLibrary") }
        show()
        goHome()
    }

    func show() { window.makeKeyAndOrderFront(nil) }

    func dismiss() {
        web.stopLoading()
        web.navigationDelegate = nil
        web.uiDelegate = nil
        window.delegate = nil
        window.close()
    }

    @objc private func leave() { onExit() }
    func windowShouldClose(_ sender: NSWindow) -> Bool { leave(); return false }
    @objc private func goHome() { web.load(URLRequest(url: home)) }
    @objc private func goBack() { web.goBack() }
    @objc private func goForward() { web.goForward() }
    @objc private func browser() { NSWorkspace.shared.open(home) }
    @objc func reloadPage() {
        if failed || web.url == nil { goHome() } else { web.reload() }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        let clicked = action.navigationType == .linkActivated && action.sourceFrame.isMainFrame
        switch LibraryRoute.route(url, home: home, clicked: clicked) {
        case .library:
            if action.targetFrame == nil {
                decisionHandler(.cancel)
                if clicked { webView.load(action.request) }
            } else {
                decisionHandler(.allow)
            }
        case .browser:
            decisionHandler(.cancel)
            NSWorkspace.shared.open(url)
        case .block:
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        failed = false
        back.isEnabled = webView.canGoBack
        forward.isEnabled = webView.canGoForward
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame, let url = frame.request.url,
              LibraryRoute.route(url, home: home, clicked: false) == .library else {
            completionHandler(nil)
            return
        }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { result in
            completionHandler(result == .OK ? panel.urls : nil)
        }
    }

    private func showError(_ error: Error) {
        let code = (error as NSError).code
        guard code != NSURLErrorCancelled, code != 102, !failed else { return }
        failed = true
        let alert = NSAlert()
        alert.messageText = zh ? "无法打开本地收藏库" : "Unable to load the local library"
        alert.addButton(withTitle: zh ? "重试" : "Retry")
        alert.addButton(withTitle: zh ? "在浏览器中打开" : "Open in browser")
        alert.addButton(withTitle: zh ? "返回启动窗口" : "Back to launcher")
        alert.beginSheetModal(for: window) { [weak self] result in
            guard let self else { return }
            self.failed = false
            switch result {
            case .alertFirstButtonReturn: self.goHome()
            case .alertSecondButtonReturn: self.browser()
            default: self.leave()
            }
        }
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        // Never replay a POST after WebKit restarts.
        showError(URLError(.cannotLoadFromNetwork))
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showError(error)
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showError(error)
    }
}
