import AppKit
import Foundation

let appName = Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String ?? "X Bookmark Manager"

func managerTask(mode: String, language: String) -> Process {
    let task = Process()
    let resource = Bundle.main.resourceURL!
    task.executableURL = resource.appendingPathComponent("runtime/bin/python3")
    task.arguments = ["-I", "-B", "-u", resource.appendingPathComponent("manager/desktop.py").path,
                      mode, language]
    task.currentDirectoryURL = resource
    task.environment = ["HOME": FileManager.default.homeDirectoryForCurrentUser.path,
                        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": NSTemporaryDirectory(),
                        "LANG": "en_US.UTF-8"]
    return task
}

// Exercise the same executable and Python environment after extracting the ZIP.
if CommandLine.arguments.dropFirst() == ["--verify-bundle"] {
    let home = URL(string: "http://127.0.0.1:8765")!
    let routes: [(String, Bool, LibraryRoute)] = [
        ("/following", false, .library), ("/connect?purpose=lists", true, .browser),
        ("https://x.com/", true, .browser), ("https://x.com/", false, .block),
        ("http://127.0.0.1:8766/", true, .block), ("file:///etc/", true, .block),
        ("http://127.0.0.1:8765@example.org/", true, .block)
    ]
    for (path, clicked, expected) in routes {
        let url = URL(string: path, relativeTo: home)!.absoluteURL
        guard LibraryRoute.route(url, home: home, clicked: clicked) == expected else { exit(1) }
    }
    for lang in ["en", "zh"] {
        let task = managerTask(mode: "check", language: lang)
        try task.run()
        task.waitUntilExit()
        if task.terminationStatus != 0 { exit(task.terminationStatus) }
    }
    exit(0)
}

@MainActor final class Controller: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 464, height: 324),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
    let title = NSTextField(labelWithString: "X Bookmark Manager")
    let detail = NSTextField(wrappingLabelWithString: "")
    let language = NSPopUpButton()
    let first = NSButton()
    let second = NSButton()
    let folder = NSButton()
    let utility = NSButton()
    let trialItem = NSMenuItem()
    let autoOpen = NSButton(checkboxWithTitle: "", target: nil, action: nil)
    var library: LibraryWindow?
    let quit = NSButton()
    var process: Process?
    var input: Pipe?
    var address: URL?
    var stopping = false
    var closing = false
    var online = false
    var chromeFound = false
    var zh: Bool { language.indexOfSelectedItem == 1 }
    func text(_ en: String, _ cn: String) -> String { zh ? cn : en }
    let support = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support").appendingPathComponent(appName)

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        let main = NSMenu()
        let submenu = NSMenu()
        trialItem.target = self
        trialItem.action = #selector(trial)
        submenu.autoenablesItems = false
        submenu.addItem(trialItem)
        submenu.addItem(.separator())
        submenu.addItem(withTitle: "Quit " + appName, action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let menuItem = NSMenuItem()
        menuItem.submenu = submenu
        main.addItem(menuItem)
        let edit = NSMenu(title: "Edit")
        for (name, selector, key) in [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"),
                                      ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                                      ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            edit.addItem(withTitle: name, action: NSSelectorFromString(selector), keyEquivalent: key)
        }
        main.addItem(withTitle: "Edit", action: nil, keyEquivalent: "").submenu = edit
        let viewMenu = NSMenu(title: "Window")
        viewMenu.addItem(withTitle: "Reload", action: #selector(reloadPage), keyEquivalent: "r").target = self
        viewMenu.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        main.addItem(withTitle: "Window", action: nil, keyEquivalent: "").submenu = viewMenu
        NSApp.mainMenu = main
        window.title = appName
        window.isReleasedWhenClosed = false
        window.delegate = self
        let view = window.contentView!
        func place(_ item: NSView, _ x: Int, _ y: Int, _ w: Int, _ h: Int) {
            item.frame = NSRect(x:x, y:y, width:w, height:h)
            view.addSubview(item)
        }
        title.font = .systemFont(ofSize: 22, weight: .semibold)
        place(title, 26, 260, 284, 34)
        language.addItems(withTitles: ["English", "简体中文"])
        let saved = UserDefaults.standard.string(forKey: "Language") ?? Locale.preferredLanguages.first ?? "en"
        language.selectItem(at: saved.hasPrefix("zh") ? 1 : 0)
        language.target = self
        language.action = #selector(refresh)
        place(language, 316, 264, 124, 28)
        detail.font = .systemFont(ofSize: 14)
        detail.textColor = .secondaryLabelColor
        place(detail, 27, 178, 410, 72)
        for button in [first, second, folder, utility, quit] {
            button.bezelStyle = .rounded
            button.target = self
            button.action = #selector(action(_:))
        }
        place(first, 20, 140, 424, 34)
        first.keyEquivalent = "\r"
        place(second, 20, 98, 424, 34)
        autoOpen.state = UserDefaults.standard.bool(forKey: "AutoOpenLocal") ? .on : .off
        autoOpen.target = self
        autoOpen.action = #selector(savePreference)
        place(autoOpen, 26, 65, 408, 24)
        place(folder, 20, 18, 162, 34)
        place(utility, 192, 18, 142, 34)
        place(quit, 344, 18, 100, 34)
        refresh()
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if autoOpen.state == .on && !NSEvent.modifierFlags.contains(.shift) { action(first) }
    }
    @objc func savePreference() {
        UserDefaults.standard.set(autoOpen.state == .on, forKey: "AutoOpenLocal")
    }
    @objc func reloadPage() { library?.reloadPage() }
    @objc func trial() {
        guard process == nil else { return }
        launch("trial")
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if let library { library.show() } else { window.makeKeyAndOrderFront(nil) }
        return false
    }
    func returnToLauncher() {
        library?.dismiss()
        library = nil
        if !closing { window.makeKeyAndOrderFront(nil) }
    }
    @objc func refresh() {
        UserDefaults.standard.set(zh ? "zh" : "en", forKey: "Language")
        title.stringValue = text(appName, appName.hasSuffix(" Dev") ? "X 收藏管理器 · 开发版" : "X 收藏管理器")
        detail.stringValue = text("Organize links without signing in. To sync or remove bookmarks on X, use a separate Chrome window.", "无需登录即可整理链接。要同步或取消 X 收藏，请选择专用 Chrome 模式。")
        trialItem.title = text("Try a temporary library", "临时体验（关闭后清空）")
        trialItem.isEnabled = true
        autoOpen.title = text("Open local library automatically at launch", "启动时直接打开本地收藏库")
        first.title = text("Open local library", "打开本地收藏库")
        second.title = text("Use dedicated Chrome", "使用专用 Chrome")
        folder.title = text("Show data folder", "显示数据文件夹")
        quit.title = text("Quit", "退出")
        utility.title = text("Run self-test", "运行自检")
        utility.isEnabled = true
        first.isEnabled = true
        second.isEnabled = true
        language.isEnabled = true
    }
    func send(_ command: String) {
        try? input?.fileHandleForWriting.write(contentsOf: Data((command + "\n").utf8))
    }
    func failure(_ code: Int32) -> String {
        switch code {
        case 10: return text("Another copy is using this library. Quit it and try again.", "另一个实例正在使用收藏库。请先退出它，再重试。")
        case 11: return text("Check FLASK_SECRET_KEY in the data folder’s .env file. Your settings were preserved.", "请检查数据文件夹中 .env 的 FLASK_SECRET_KEY。原设置已保留。")
        case 12: return text("Install Google Chrome to sync with X, or open the local library without Chrome.", "同步 X 需要安装 Google Chrome。也可以直接打开本地收藏库。")
        case 13: return text("Check available disk space and access to the data folder. Keep your database.", "请检查磁盘空间和数据文件夹权限。请保留原数据库。")
        case 14: return text("Could not connect to dedicated Chrome. Close its window and try again.", "无法连接专用 Chrome。请关闭专用窗口后重试。")
        case 15: return text("Could not start the local web server. Check local network restrictions.", "本地网页服务启动失败。请检查本机网络限制。")
        case 16: return text("The dedicated Chrome profile is unavailable. Close the previous dedicated session, then try again. Keep your regular Chrome open.", "专用 Chrome 资料目录不可用。请先关闭上次的专用会话后重试，无需关闭日常使用的 Chrome。")
        case 17: return text("Dedicated Chrome disconnected. Reopen it and check your account before syncing again. Check any pending removals on X.", "专用 Chrome 连接中断。请重新打开专用窗口，确认账号后再同步。如有未确认的取消操作，请先到 X 核对。")
        case 18: return text("The library database cannot be read. Quit and back up the data folder before restoring a known good copy.", "收藏数据库无法读取。请先退出并备份数据文件夹，再从可用的备份恢复。")
        default: return text("The app stopped unexpectedly. Run the self-test or reinstall the app. Keep your data folder.", "应用异常停止。请运行自检或重新安装应用，保留数据文件夹。")
        }
    }
    func stopService() {
        guard !stopping else { return }
        stopping = true
        returnToLauncher()
        first.isEnabled = false
        second.isEnabled = false
        utility.isEnabled = false
        detail.stringValue = text("Saving the current operation. Remaining items will be left for later.", "正在保存当前操作，未处理的项目将留待下次继续。")
        send("quit")
    }
    @objc func action(_ sender: NSButton) {
        if sender === quit { NSApp.terminate(nil); return }
        if sender === folder {
            try? FileManager.default.createDirectory(at: support, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            NSWorkspace.shared.open(support)
            return
        }
        if process != nil {
            if sender === utility { stopService(); return }
            if online { send(sender === first ? "open" : "login") }
            else { library?.show() }
            return
        }
        launch(sender === utility ? "diagnose" : (sender === second ? "chrome" : "local"))
    }
    func launch(_ mode: String) {
        trialItem.isEnabled = false
        online = mode == "chrome"
        let testing = mode == "diagnose"
        chromeFound = false
        let task = managerTask(mode: mode, language: zh ? "zh" : "en")
        let commands = Pipe(), output = Pipe()
        task.standardInput = commands
        task.standardOutput = output
        task.standardError = FileHandle.nullDevice
        input = commands
        process = task
        first.isEnabled = false
        second.isEnabled = false
        language.isEnabled = false
        utility.isEnabled = false
        detail.stringValue = testing
            ? text("Testing the bundled runtime and local server with a temporary library…", "正在使用临时收藏库检查内置环境和本地服务…")
            : text("Opening your library…", "正在打开收藏库…")
        // Deliver all status lines before interpreting the exit code.
        let drained = DispatchGroup()
        drained.enter()
        task.terminationHandler = { p in
            drained.notify(queue: .main) {
                MainActor.assumeIsolated { self.finish(p.terminationStatus, testing: testing) }
            }
        }
        do { try task.run() } catch {
            drained.leave()
            process = nil
            input = nil
            refresh()
            detail.stringValue = error.localizedDescription
            return
        }
        DispatchQueue.global().async {
            defer { drained.leave() }
            var pending = Data()
            while true {
                let bytes = output.fileHandleForReading.availableData
                if bytes.isEmpty { break }
                pending.append(bytes)
                while let end = pending.firstIndex(of: 10) {
                    let line = String(decoding: pending[..<end], as: UTF8.self)
                    pending.removeSubrange(...end)
                    DispatchQueue.main.async {
                        guard self.process === task, !self.stopping else { return }
                        if testing {
                            if line == "CHROME_FOUND" { self.chromeFound = true }
                            return
                        }
                        if self.online && line == "PAGE_ERROR" {
                            self.detail.stringValue = self.text("Page unavailable. Check your connection, then try again. If Chrome closed, switch modes and reopen it.", "页面无法打开。请检查网络后重试。若专用 Chrome 已关闭，请切换模式后重新打开。")
                            return
                        }
                        if self.online && line == "PAGE_READY" {
                            self.showChromeInstructions()
                            return
                        }
                        guard self.address == nil, line.hasPrefix("URL http://127.0.0.1:"),
                              let port = UInt16(line.dropFirst("URL http://127.0.0.1:".count)), port > 0,
                              let url = URL(string: "http://127.0.0.1:\(port)") else { return }
                        self.utility.title = self.text("Switch mode", "切换模式")
                        self.utility.isEnabled = true
                        self.address = url
                        self.first.title = self.text("Reopen library", "重新打开收藏库")
                        self.first.isEnabled = true
                        if self.online { self.second.title = self.text("Sign in to X", "登录 X") }
                        self.second.isEnabled = self.online
                        if self.online {
                            self.showChromeInstructions()
                        } else {
                            self.library = LibraryWindow(home: url, zh: self.zh, trial: mode == "trial") { [weak owner = self] in
                                owner?.stopService()
                            }
                            self.window.orderOut(nil)
                        }
                    }
                }
            }
        }
    }
    func finish(_ code: Int32, testing: Bool) {
        returnToLauncher()
        process = nil
        input = nil
        address = nil
        if closing { NSApp.reply(toApplicationShouldTerminate: true); return }
        stopping = false
        refresh()
        if code != 0 {
            detail.stringValue = failure(code)
        } else if testing {
            detail.stringValue = chromeFound
                ? text("Local checks passed. Chrome found. Sign in to X in dedicated Chrome to test sync.", "本地自检通过，已找到 Chrome。同步需要在专用 Chrome 中登录 X，自检不会访问账号。")
                : text("Local checks passed. To sync with X, install Google Chrome in Applications.", "本地自检通过。未找到 Chrome。需要同步时，请将 Google Chrome 安装到「应用程序」。")
        }
    }
    func showChromeInstructions() {
        detail.stringValue = text("Sign in to X in the dedicated window, then reopen the library and choose Sync X bookmarks.", "请在专用窗口中登录 X，再点「重新打开收藏库」，选择「同步 X 收藏」。")
    }
    func windowShouldClose(_ sender: NSWindow) -> Bool { NSApp.terminate(nil); return false }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard process != nil else { return .terminateNow }
        closing = true
        quit.isEnabled = false
        stopService()
        return .terminateLater
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let controller = Controller()
    app.setActivationPolicy(.regular)
    app.delegate = controller
    withExtendedLifetime(controller) { app.run() }
}
