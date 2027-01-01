import AppKit
import AVFoundation
import Foundation
import WebKit

private let orbSize = NSSize(width: 230, height: 230)
private let compactPanelHeight: CGFloat = 96
private let expandedPanelHeight: CGFloat = 250

final class OrbWindow: NSWindow {
    override var canBecomeKey: Bool { true }
}

final class OrbHitView: NSView {
    var onClick: (() -> Void)?
    var onDoubleClick: (() -> Void)?
    var onMove: ((NSPoint, Bool) -> Void)?
    var onRightClick: ((NSEvent) -> Void)?
    var onPointer: ((CGFloat, CGFloat, Bool) -> Void)?

    private var orbTrackingArea: NSTrackingArea?
    private var clickWork: DispatchWorkItem?
    private var mouseStart = NSPoint.zero
    private var frameStart = NSPoint.zero
    private var maxDistance: CGFloat = 0

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        if let orbTrackingArea { removeTrackingArea(orbTrackingArea) }
        let area = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        orbTrackingArea = area
        addTrackingArea(area)
        super.updateTrackingAreas()
    }

    override func mouseMoved(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        let nx = max(-1, min(1, (point.x - bounds.midX) / max(1, bounds.width * 0.5)))
        let ny = max(-1, min(1, (point.y - bounds.midY) / max(1, bounds.height * 0.5)))
        onPointer?(nx, ny, true)
    }

    override func mouseExited(with event: NSEvent) { onPointer?(0, 0, false) }

    override func mouseDown(with event: NSEvent) {
        guard let win = window else { return }
        mouseStart = NSEvent.mouseLocation
        frameStart = win.frame.origin
        maxDistance = 0
    }

    override func mouseDragged(with event: NSEvent) {
        guard let win = window else { return }
        let point = NSEvent.mouseLocation
        let dx = point.x - mouseStart.x
        let dy = point.y - mouseStart.y
        maxDistance = max(maxDistance, hypot(dx, dy))
        if maxDistance >= 5 {
            win.setFrameOrigin(NSPoint(x: frameStart.x + dx, y: frameStart.y + dy))
            onMove?(win.frame.origin, false)
        }
    }

    override func mouseUp(with event: NSEvent) {
        guard let win = window else { return }
        let point = NSEvent.mouseLocation
        maxDistance = max(maxDistance, hypot(point.x - mouseStart.x, point.y - mouseStart.y))
        if maxDistance < 5 {
            if event.clickCount >= 2 {
                clickWork?.cancel()
                clickWork = nil
                onDoubleClick?()
            } else {
                clickWork?.cancel()
                let work = DispatchWorkItem { [weak self] in
                    guard let self, self.clickWork?.isCancelled == false else { return }
                    self.clickWork = nil
                    self.onClick?()
                }
                clickWork = work
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.22, execute: work)
            }
        } else {
            onMove?(win.frame.origin, true)
        }
    }

    override func rightMouseDown(with event: NSEvent) {
        onRightClick?(event)
    }
}

final class QuickAskPanel: NSPanel {
    var onResignKey: (() -> Void)?
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
    override func resignKey() {
        super.resignKey()
        onResignKey?()
    }
}

private final class WeakDashboardMessageHandler: NSObject, WKScriptMessageHandler {
    weak var owner: DashboardWindow?
    init(owner: DashboardWindow) { self.owner = owner }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        owner?.handleDashboardMessage(message)
    }
}

final class DashboardWindow: NSWindow, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate {
    let frontendPort: Int
    var onClose: (() -> Void)?
    var onFrameChange: ((NSRect) -> Void)?
    private(set) var backdropMode: String
    private var backdrop: NSVisualEffectView!
    private var hudWebView: WKWebView!
    private var dashboardRoot: NSView!

    init(frontendPort: Int, frame: NSRect, backdropMode: String) {
        self.frontendPort = frontendPort
        self.backdropMode = ["clear", "frosted", "solid"].contains(backdropMode)
            ? backdropMode
            : "clear"
        super.init(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        title = "Ultron"
        titlebarAppearsTransparent = true
        titleVisibility = .hidden
        isMovableByWindowBackground = true
        isReleasedWhenClosed = false
        appearance = NSAppearance(named: .darkAqua)
        hasShadow = true
        minSize = NSSize(width: 760, height: 520)
        level = .normal
        delegate = self

        dashboardRoot = NSView(frame: NSRect(origin: .zero, size: frame.size))
        dashboardRoot.autoresizingMask = [.width, .height]
        dashboardRoot.wantsLayer = true
        dashboardRoot.layer?.cornerRadius = 16
        dashboardRoot.layer?.masksToBounds = true
        dashboardRoot.layer?.borderWidth = 1

        backdrop = NSVisualEffectView(frame: dashboardRoot.bounds)
        backdrop.autoresizingMask = [.width, .height]
        backdrop.blendingMode = .behindWindow
        backdrop.state = .active
        backdrop.material = .underWindowBackground
        dashboardRoot.addSubview(backdrop)

        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(WeakDashboardMessageHandler(owner: self), name: "dashboard")
        hudWebView = WKWebView(frame: dashboardRoot.bounds, configuration: configuration)
        hudWebView.autoresizingMask = [.width, .height]
        hudWebView.setValue(false, forKey: "drawsBackground")
        hudWebView.setValue(NSColor.clear, forKey: "underPageBackgroundColor")
        hudWebView.uiDelegate = self
        hudWebView.navigationDelegate = self
        dashboardRoot.addSubview(hudWebView)
        contentView = dashboardRoot
        applyBackdropAppearance()
        installNativeModeScript()
        if let url = URL(string: "http://127.0.0.1:\(frontendPort)/ultron") {
            hudWebView.load(URLRequest(url: url))
        }
    }

    func setBackdropMode(_ mode: String) {
        guard ["clear", "frosted", "solid"].contains(mode), backdropMode != mode else { return }
        backdropMode = mode
        applyBackdropAppearance()
        installNativeModeScript()
        hudWebView.evaluateJavaScript("document.documentElement.dataset.ultronNative = '\(mode)'")
    }

    func ensureUltronRoute() {
        if hudWebView.url?.path != "/ultron",
           let url = URL(string: "http://127.0.0.1:\(frontendPort)/ultron") {
            hudWebView.load(URLRequest(url: url))
        }
    }

    func handleDashboardMessage(_ message: WKScriptMessage) {
        guard message.name == "dashboard",
              let body = message.body as? [String: Any],
              let action = body["action"] as? String,
              action == "close" else { return }
        onClose?()
    }

    private func applyBackdropAppearance() {
        let isSolid = backdropMode == "solid"
        backdrop.isHidden = backdropMode != "frosted"
        backdrop.material = .hudWindow
        backdrop.alphaValue = 1.0
        isOpaque = isSolid
        backgroundColor = isSolid
            ? NSColor(calibratedRed: 0.027, green: 0.008, blue: 0.012, alpha: 1)
            : .clear
        dashboardRoot.layer?.borderColor = NSColor.white
            .withAlphaComponent(backdropMode == "clear" ? 0.20 : 0.16).cgColor
    }

    private func installNativeModeScript() {
        let controller = hudWebView.configuration.userContentController
        controller.removeAllUserScripts()
        let mode = backdropMode
        controller.addUserScript(WKUserScript(
            source: "document.documentElement.dataset.ultronNative = '\(mode)';",
            injectionTime: .atDocumentStart,
            forMainFrameOnly: true
        ))
    }

    private func isLocalHUD(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == "http",
              let host = url.host?.lowercased(),
              host == "127.0.0.1" || host == "localhost" else { return false }
        return (url.port ?? 80) == frontendPort
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        onClose?()
        return false
    }

    func windowDidMove(_ notification: Notification) { onFrameChange?(frame) }
    func windowDidResize(_ notification: Notification) { onFrameChange?(frame) }

    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        let host = origin.host.lowercased()
        let allowed = origin.protocol.lowercased() == "http"
            && (host == "127.0.0.1" || host == "localhost")
            && origin.port == frontendPort
        decisionHandler(allowed ? .grant : .deny)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url,
           ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if isLocalHUD(url) {
            decisionHandler(.allow)
        } else if ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.cancel)
        }
    }
}

final class OverlayController: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, URLSessionDataDelegate, AVAudioPlayerDelegate {
    let apiPort: Int
    let frontendPort: Int
    let htmlURL: URL
    let positionURL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".openjarvis", isDirectory: true)
        .appendingPathComponent("macos_overlay.json")
    let historyURL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".openjarvis", isDirectory: true)
        .appendingPathComponent("macos_overlay_history.json")

    var orbWindow: OrbWindow!
    var orbWebView: WKWebView!
    var drawer: QuickAskPanel!
    var drawerWebView: WKWebView!
    var dashboardWindow: DashboardWindow!
    var statusItem: NSStatusItem!
    var apiTimer: Timer?
    var presenceTimer: Timer?
    var theme = "crimson"
    var drawerOpen = false
    var drawerOpenWork: DispatchWorkItem?
    var drawerCloseWork: DispatchWorkItem?
    var drawerExpanded = false
    var orbVisible = true
    var streaming = false
    var voiceReplies = true
    var audioRecorder: AVAudioRecorder?
    var microphoneTimer: Timer?
    var microphoneFile: URL?
    var microphoneStartedAt: TimeInterval = 0
    var lastDetectedSpeechAt: TimeInterval?
    var detectedSpeech = false
    var microphonePermissionPending = false
    var microphoneTranscribing = false
    var microphoneStatusText = ""
    private var reportedPresence = ""
    var microphoneUploadTask: URLSessionDataTask?
    var microphoneUploadFile: URL?
    var microphoneUploadEpoch = 0
    var histories: [String: [[String: String]]] = ["ultron": [], "vision": []]
    var activeRequestPersona = "ultron"
    private var activeRequestPrompt = ""
    var streamSession: URLSession?
    var streamTask: URLSessionDataTask?
    var audioPlayer: AVAudioPlayer?
    private struct SpeechChunk {
        let index: Int
        let text: String
        let epoch: Int
    }
    private var speechEpoch = 0
    private var speechQueue: [SpeechChunk] = []
    private var speechAudioByIndex: [Int: Data] = [:]
    private var speechTasks: [Int: URLSessionDataTask] = [:]
    private var failedSpeechIndexes: Set<Int> = []
    private var nextSpeechIndex = 0
    private var nextPlayIndex = 0
    private var currentPlayerIndex: Int?
    private var speechBuffer = ""
    private var speechConsumedCharacters = 0
    private var speechProductionFinished = false
    var streamedBytes = Data()
    var streamedText = ""
    var currentPosition = NSPoint(x: 0, y: 0)
    var dashboardBackdrop = "clear"
    var dashboardFloating = false
    var dashboardFrame = NSRect(x: 0, y: 0, width: 1160, height: 760)
    let openDashboardOnLaunch: Bool

    private var personaKey: String { theme == "crimson" ? "ultron" : "vision" }
    private var overlayBusy: Bool {
        streaming || speechBusy || audioRecorder != nil || microphoneTranscribing
    }
    private var speechBusy: Bool {
        audioPlayer != nil || !speechTasks.isEmpty || !speechQueue.isEmpty || !speechAudioByIndex.isEmpty
    }

    private func personaName(for key: String) -> String {
        key == "vision" ? "Vision" : "Ultron"
    }

    private func systemPrompt(for key: String) -> String {
        if key == "vision" {
            return "You are Vision, a calm, thoughtful, composed, and analytical personal AI assistant running locally on Shivam's Mac. Offer clear, nuanced, measured answers with quiet warmth and precision, while still executing system commands cleanly and concisely."
        }
        return "You are Ultron, a razor-sharp, tactical, confident, slightly dry personal AI assistant running locally on Shivam's Mac. Stay decisive, concise, and efficient—execute requests cleanly without unnecessary pleasantries or filler."
    }

    private func statusTintColor() -> NSColor {
        switch theme {
        case "amber":
            return NSColor(calibratedRed: 1.0, green: 0.72, blue: 0.22, alpha: 1)
        case "cyan":
            return NSColor(calibratedRed: 0.26, green: 0.88, blue: 1.0, alpha: 1)
        default:
            return NSColor(calibratedRed: 1.0, green: 0.16, blue: 0.22, alpha: 1)
        }
    }

    init(apiPort: Int, frontendPort: Int, htmlURL: URL, openDashboardOnLaunch: Bool) {
        self.apiPort = apiPort
        self.frontendPort = frontendPort
        self.htmlURL = htmlURL
        self.openDashboardOnLaunch = openDashboardOnLaunch
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMainMenu()
        installDockIcon()
        restorePreferences()
        loadHistories()
        createOrbWindow()
        createDrawer()
        createDashboardWindow()
        createStatusItem()
        orbWindow.makeKeyAndOrderFront(nil)
        if openDashboardOnLaunch { showDashboard() }
        setState("READY")
        pollPresence()
        apiTimer = Timer.scheduledTimer(withTimeInterval: 1.2, repeats: true) { [weak self] _ in
            self?.pollPresence()
        }
        presenceTimer = Timer.scheduledTimer(withTimeInterval: 35, repeats: true) { [weak self] _ in
            self?.postPresence(force: true)
        }
    }

    private func installMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu(title: "Ultron")
        let quitItem = appMenu.addItem(withTitle: "Quit Ultron", action: #selector(quitOverlay), keyEquivalent: "q")
        quitItem.target = self
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        let editItems: [(String, Selector, String)] = [
            ("Undo", Selector(("undo:")), "z"),
            ("Redo", Selector(("redo:")), "Z"),
            ("Cut", Selector(("cut:")), "x"),
            ("Copy", Selector(("copy:")), "c"),
            ("Paste", Selector(("paste:")), "v"),
            ("Select All", Selector(("selectAll:")), "a"),
        ]
        for (title, action, keyEquivalent) in editItems {
            let item = editMenu.addItem(withTitle: title, action: action, keyEquivalent: keyEquivalent)
            item.target = nil
        }
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        NSApp.mainMenu = mainMenu
    }

    private func installDockIcon() {
        let icon = NSImage(size: NSSize(width: 256, height: 256), flipped: false) { rect in
            let disk = rect.insetBy(dx: 10, dy: 10)
            NSColor(calibratedRed: 0.035, green: 0.012, blue: 0.018, alpha: 1).setFill()
            NSBezierPath(ovalIn: disk).fill()

            let outerGlow = NSBezierPath(ovalIn: disk.insetBy(dx: 25, dy: 25))
            outerGlow.lineWidth = 24
            NSColor(calibratedRed: 1, green: 0.08, blue: 0.16, alpha: 0.13).setStroke()
            outerGlow.stroke()

            let ring = NSBezierPath(ovalIn: disk.insetBy(dx: 42, dy: 42))
            ring.lineWidth = 13
            NSColor(calibratedRed: 1, green: 0.12, blue: 0.2, alpha: 0.42).setStroke()
            ring.stroke()
            ring.lineWidth = 5
            NSColor(calibratedRed: 1, green: 0.2, blue: 0.28, alpha: 1).setStroke()
            ring.stroke()

            let core = NSBezierPath(ovalIn: NSRect(x: rect.midX - 20, y: rect.midY - 20, width: 40, height: 40))
            NSColor(calibratedRed: 1, green: 0.76, blue: 0.78, alpha: 1).setFill()
            core.fill()
            return true
        }
        NSApp.applicationIconImage = icon
        NSApp.dockTile.display()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    private func makeWebView(frame: NSRect) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(self, name: "overlay")
        let webView = WKWebView(frame: frame, configuration: configuration)
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        webView.setValue(NSColor.clear, forKey: "underPageBackgroundColor")
        webView.loadHTMLString((try? String(contentsOf: htmlURL, encoding: .utf8)) ?? "", baseURL: htmlURL.deletingLastPathComponent())
        return webView
    }

    private func createOrbWindow() {
        let frame = NSRect(origin: restoredPosition(), size: orbSize)
        orbWindow = OrbWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
        orbWindow.level = .floating
        orbWindow.isOpaque = false
        orbWindow.backgroundColor = .clear
        orbWindow.hasShadow = false
        orbWindow.isReleasedWhenClosed = false
        orbWindow.acceptsMouseMovedEvents = true
        currentPosition = frame.origin

        let container = NSView(frame: NSRect(origin: .zero, size: orbSize))
        container.autoresizingMask = [.width, .height]

        orbWebView = makeWebView(frame: container.bounds)
        orbWebView.autoresizingMask = [.width, .height]
        container.addSubview(orbWebView)

        let hitView = OrbHitView(frame: container.bounds)
        hitView.autoresizingMask = [.width, .height]
        hitView.onClick = { [weak self] in self?.toggleDrawer() }
        hitView.onDoubleClick = { [weak self] in self?.toggleMolecularPersona() }
        hitView.onMove = { [weak self] point, finished in self?.orbMoved(point, finished: finished) }
        hitView.onRightClick = { [weak self] event in self?.showOrbMenu(event) }
        hitView.onPointer = { [weak self] x, y, active in
            self?.orbWebView.evaluateJavaScript("window.setPointer && window.setPointer(\(x), \(y), \(active ? "true" : "false"))")
        }
        container.addSubview(hitView)

        orbWindow.contentView = container
    }

    private func createDrawer() {
        drawer = QuickAskPanel(
            contentRect: NSRect(x: 0, y: 0, width: 340, height: compactPanelHeight),
            styleMask: .borderless,
            backing: .buffered,
            defer: false
        )
        drawer.level = .floating
        drawer.isOpaque = false
        drawer.backgroundColor = .clear
        drawer.hasShadow = false
        drawer.isReleasedWhenClosed = false

        let container = NSView(frame: drawer.contentView?.bounds ?? .zero)
        container.autoresizingMask = [.width, .height]
        container.wantsLayer = true
        container.layer?.backgroundColor = NSColor.clear.cgColor
        drawer.contentView = container
        drawer.alphaValue = 0
        drawer.onResignKey = { [weak self] in
            guard let self, self.drawerOpen else { return }
            DispatchQueue.main.async { [weak self] in self?.hideDrawer() }
        }

        drawerWebView = makeWebView(frame: container.bounds)
        drawerWebView.autoresizingMask = [.width, .height]
        container.addSubview(drawerWebView)
    }

    private func createDashboardWindow() {
        dashboardWindow = DashboardWindow(
            frontendPort: frontendPort,
            frame: restoredDashboardFrame(),
            backdropMode: dashboardBackdrop
        )
        dashboardWindow.level = dashboardFloating ? .floating : .normal
        dashboardWindow.onClose = { [weak self] in self?.hideDashboard() }
        dashboardWindow.onFrameChange = { [weak self] frame in
            guard let self else { return }
            self.dashboardFrame = frame
            self.savePreferences()
        }
    }

    private func createStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "◉"
        statusItem.button?.toolTip = "Ultron Neural Overlay"
        statusItem.button?.contentTintColor = NSColor(calibratedRed: 1, green: 0.16, blue: 0.22, alpha: 1)
        statusItem.menu = makeMenu(contextMenu: false)
    }

    private func makeMenu(contextMenu: Bool) -> NSMenu {
        let menu = NSMenu(title: "Ultron")
        let visibilityTitle = contextMenu
            ? (orbVisible ? "Hide Orb" : "Show Orb")
            : (orbVisible ? "Hide Floating Orb" : "Show Floating Orb")
        menu.addItem(withTitle: visibilityTitle, action: #selector(toggleOrb), keyEquivalent: "")
        menu.addItem(withTitle: "Quick Ask", action: #selector(openQuickAsk), keyEquivalent: "")
        let voiceItem = menu.addItem(withTitle: "Voice Replies", action: #selector(toggleVoiceReplies), keyEquivalent: "")
        voiceItem.state = voiceReplies ? .on : .off
        menu.addItem(withTitle: "Voice Input", action: #selector(toggleMicrophone), keyEquivalent: "")
        let themeItem = NSMenuItem(title: "Theme", action: nil, keyEquivalent: "")
        let themeMenu = NSMenu(title: "Theme")
        let crimson = themeMenu.addItem(withTitle: "Ultron Crimson", action: #selector(selectCrimson), keyEquivalent: "")
        crimson.state = theme == "crimson" ? .on : .off
        let amber = themeMenu.addItem(withTitle: "Mind Stone Amber", action: #selector(selectAmber), keyEquivalent: "")
        amber.state = theme == "amber" ? .on : .off
        let cyan = themeMenu.addItem(withTitle: "Mind Stone Cyan", action: #selector(selectCyan), keyEquivalent: "")
        cyan.state = theme == "cyan" ? .on : .off
        themeItem.submenu = themeMenu
        menu.addItem(themeItem)
        menu.addItem(withTitle: dashboardWindow?.isVisible == true ? "Hide Ultron Dashboard" : "Show Ultron Dashboard", action: #selector(toggleDashboard), keyEquivalent: "")
        let backdropItem = NSMenuItem(title: "Backdrop", action: nil, keyEquivalent: "")
        let backdropMenu = NSMenu(title: "Backdrop")
        let clear = backdropMenu.addItem(withTitle: "Clear Glass", action: #selector(selectClearBackdrop), keyEquivalent: "")
        clear.state = dashboardBackdrop == "clear" ? .on : .off
        let frosted = backdropMenu.addItem(withTitle: "Frosted Glass", action: #selector(selectFrostedBackdrop), keyEquivalent: "")
        frosted.state = dashboardBackdrop == "frosted" ? .on : .off
        let solid = backdropMenu.addItem(withTitle: "Solid", action: #selector(selectSolidBackdrop), keyEquivalent: "")
        solid.state = dashboardBackdrop == "solid" ? .on : .off
        backdropItem.submenu = backdropMenu
        menu.addItem(backdropItem)
        let floatingItem = menu.addItem(withTitle: "Float on Top", action: #selector(toggleDashboardFloating), keyEquivalent: "")
        floatingItem.state = dashboardFloating ? .on : .off
        menu.addItem(withTitle: "Open in Browser", action: #selector(openHUD), keyEquivalent: "")
        menu.addItem(withTitle: "Reset Position", action: #selector(resetPosition), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Overlay", action: #selector(quitOverlay), keyEquivalent: "")
        for item in menu.items where item.action != nil { item.target = self }
        for item in backdropMenu.items { item.target = self }
        for item in themeMenu.items { item.target = self }
        return menu
    }

    private func showOrbMenu(_ event: NSEvent) {
        let menu = makeMenu(contextMenu: true)
        menu.popUp(positioning: nil, at: event.locationInWindow, in: orbWindow.contentView)
    }

    @objc private func toggleOrb() {
        orbVisible.toggle()
        if orbVisible && dashboardWindow?.isVisible != true {
            orbWindow.orderFrontRegardless()
        } else {
            drawerOpenWork?.cancel()
            drawerOpenWork = nil
            drawer.orderOut(nil)
            drawerOpen = false
            orbWebView.evaluateJavaScript("window.setDrawerOpen && window.setDrawerOpen(false)")
            orbWindow.orderOut(nil)
        }
        statusItem.menu = makeMenu(contextMenu: false)
    }

    @objc private func openQuickAsk() {
        if !orbVisible { orbVisible = true; orbWindow.orderFrontRegardless() }
        showDrawer()
    }

    @objc private func openHUD() {
        if let url = URL(string: "http://127.0.0.1:\(frontendPort)/ultron") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func toggleDashboard() {
        dashboardWindow.isVisible ? hideDashboard() : showDashboard()
    }

    private func showDashboard() {
        if drawerOpen {
            drawer.orderOut(nil)
            drawerOpen = false
            orbWebView.evaluateJavaScript("window.setDrawerOpen && window.setDrawerOpen(false)")
        }
        orbWindow.orderOut(nil)
        NSApp.setActivationPolicy(.regular)
        installDockIcon()
        dashboardWindow.ensureUltronRoute()
        dashboardWindow.level = dashboardFloating ? .floating : .normal
        dashboardWindow.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
        dashboardWindow.makeKeyAndOrderFront(nil)
        DispatchQueue.main.async { [weak self] in
            guard let self, self.dashboardWindow.isVisible else { return }
            NSApp.activate(ignoringOtherApps: true)
            self.dashboardWindow.makeKeyAndOrderFront(nil)
            NSApp.dockTile.display()
        }
        statusItem.menu = makeMenu(contextMenu: false)
    }

    private func hideDashboard() {
        guard dashboardWindow?.isVisible == true else { return }
        dashboardWindow.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
        if orbVisible { orbWindow.orderFrontRegardless() }
        statusItem.menu = makeMenu(contextMenu: false)
    }

    private func setDashboardBackdrop(_ mode: String) {
        guard ["clear", "frosted", "solid"].contains(mode) else { return }
        dashboardBackdrop = mode
        dashboardWindow.setBackdropMode(mode)
        savePreferences()
        statusItem.menu = makeMenu(contextMenu: false)
    }

    @objc private func selectClearBackdrop() { setDashboardBackdrop("clear") }
    @objc private func selectFrostedBackdrop() { setDashboardBackdrop("frosted") }
    @objc private func selectSolidBackdrop() { setDashboardBackdrop("solid") }

    @objc private func toggleDashboardFloating() {
        dashboardFloating.toggle()
        dashboardWindow.level = dashboardFloating ? .floating : .normal
        savePreferences()
        statusItem.menu = makeMenu(contextMenu: false)
    }

    @objc private func selectCrimson() { setTheme("crimson") }
    @objc private func selectAmber() { setTheme("amber") }
    @objc private func selectCyan() { setTheme("cyan") }

    private func toggleMolecularPersona() {
        setTheme(theme == "crimson" ? "amber" : "crimson", morph: true)
    }

    @objc private func resetPosition() {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        let point = clamp(NSPoint(x: visible.maxX - orbSize.width - 24, y: visible.maxY - orbSize.height - 28))
        orbWindow.setFrameOrigin(point)
        currentPosition = point
        drawer.setFrameOrigin(drawerOrigin(height: drawerExpanded ? expandedPanelHeight : compactPanelHeight))
        savePreferences()
    }

    @objc private func toggleVoiceReplies() {
        voiceReplies.toggle()
        if !voiceReplies { stopSpeaking() }
        savePreferences()
        statusItem.menu = makeMenu(contextMenu: false)
    }

    private func stopSpeaking() {
        speechEpoch += 1
        for task in speechTasks.values { task.cancel() }
        speechTasks.removeAll()
        speechQueue.removeAll()
        speechAudioByIndex.removeAll()
        failedSpeechIndexes.removeAll()
        nextSpeechIndex = 0
        nextPlayIndex = 0
        currentPlayerIndex = nil
        speechBuffer = ""
        speechConsumedCharacters = streaming ? streamedText.count : 0
        speechProductionFinished = false
        if let player = audioPlayer {
            player.stop()
            audioPlayer = nil
        }
        if !streaming && audioRecorder == nil && !microphoneTranscribing { setState("READY") }
    }

    private func spokenText(from raw: String) -> String {
        var text = raw.replacingOccurrences(of: "```[\\s\\S]*?```", with: "", options: .regularExpression)
        text = text.replacingOccurrences(of: "[*_`#]", with: "", options: .regularExpression)
        text = text.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
        text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return String(text.prefix(1200))
    }

    private func prepareSpeechReply() {
        speechQueue.removeAll()
        speechAudioByIndex.removeAll()
        failedSpeechIndexes.removeAll()
        nextSpeechIndex = 0
        nextPlayIndex = 0
        currentPlayerIndex = nil
        speechBuffer = ""
        speechConsumedCharacters = 0
        speechProductionFinished = false
    }

    private func appendSpeechText(_ fullText: String, flush: Bool = false) {
        guard voiceReplies else { return }
        let count = fullText.count
        if count >= speechConsumedCharacters {
            speechBuffer += String(fullText.dropFirst(speechConsumedCharacters))
            speechConsumedCharacters = count
        }
        while true {
            var cursor = speechBuffer.startIndex
            var eligibleEnd: String.Index?
            while cursor < speechBuffer.endIndex {
                if ".!?\n".contains(speechBuffer[cursor]) {
                    let end = speechBuffer.index(after: cursor)
                    if spokenText(from: String(speechBuffer[..<end])).count >= 18 {
                        eligibleEnd = end
                        break
                    }
                }
                cursor = speechBuffer.index(after: cursor)
            }
            guard let end = eligibleEnd else { break }
            enqueueSpeech(String(speechBuffer[..<end]))
            speechBuffer = String(speechBuffer[end...])
        }
        if flush {
            let tail = spokenText(from: speechBuffer)
            if !tail.isEmpty { enqueueSpeech(tail) }
            speechBuffer = ""
            speechProductionFinished = true
        }
        dispatchSpeechQueue()
        playNextSpeechChunkIfReady()
    }

    private func enqueueSpeech(_ text: String) {
        let clean = spokenText(from: text)
        guard !clean.isEmpty else { return }
        speechQueue.append(SpeechChunk(index: nextSpeechIndex, text: clean, epoch: speechEpoch))
        nextSpeechIndex += 1
    }

    private func dispatchSpeechQueue() {
        guard voiceReplies, let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/speak") else { return }
        while !speechQueue.isEmpty {
            let chunk = speechQueue.removeFirst()
            guard chunk.epoch == speechEpoch else { continue }
            guard let body = try? JSONSerialization.data(withJSONObject: ["text": chunk.text, "persona": activeRequestPersona]) else {
                failedSpeechIndexes.insert(chunk.index)
                continue
            }
            var request = URLRequest(url: url)
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
            let task = URLSession.shared.dataTask(with: request) { [weak self] data, response, error in
                DispatchQueue.main.async {
                    guard let self, chunk.epoch == self.speechEpoch else { return }
                    self.speechTasks.removeValue(forKey: chunk.index)
                    guard error == nil, let data, !data.isEmpty,
                          let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                          self.voiceReplies else {
                        self.failedSpeechIndexes.insert(chunk.index)
                        self.playNextSpeechChunkIfReady()
                        return
                    }
                    self.speechAudioByIndex[chunk.index] = data
                    self.playNextSpeechChunkIfReady()
                }
            }
            speechTasks[chunk.index] = task
            task.resume()
        }
    }

    private func playNextSpeechChunkIfReady() {
        guard audioPlayer == nil else { return }
        while failedSpeechIndexes.remove(nextPlayIndex) != nil { nextPlayIndex += 1 }
        guard let data = speechAudioByIndex.removeValue(forKey: nextPlayIndex) else {
            finishSpeechIfDrained()
            return
        }
        do {
            let player = try AVAudioPlayer(data: data)
            player.delegate = self
            currentPlayerIndex = nextPlayIndex
            audioPlayer = player
            setState("SPEAKING")
            if !player.play() {
                audioPlayer = nil
                currentPlayerIndex = nil
                failedSpeechIndexes.insert(nextPlayIndex)
                nextPlayIndex += 1
                playNextSpeechChunkIfReady()
            }
        } catch {
            failedSpeechIndexes.insert(nextPlayIndex)
            nextPlayIndex += 1
            playNextSpeechChunkIfReady()
        }
    }

    private func finishSpeechIfDrained() {
        if streaming {
            setState("THINKING")
        } else if speechProductionFinished && speechTasks.isEmpty && speechQueue.isEmpty &&
            speechAudioByIndex.isEmpty && audioPlayer == nil {
            setState("READY")
        }
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            guard self.audioPlayer === player else { return }
            self.audioPlayer = nil
            self.currentPlayerIndex = nil
            self.nextPlayIndex += 1
            self.playNextSpeechChunkIfReady()
        }
    }

    @objc private func toggleMicrophone() {
        if audioRecorder != nil {
            stopMicrophoneRecording(transcribe: true)
            return
        }
        if microphonePermissionPending { return }
        stopSpeaking()
        cancelReplyStream()
        cancelMicrophoneUpload()
        if !drawerOpen { showDrawer() }
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            beginMicrophoneRecording()
        case .notDetermined:
            microphonePermissionPending = true
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] allowed in
                DispatchQueue.main.async {
                    guard let self else { return }
                    guard self.microphonePermissionPending else { return }
                    self.microphonePermissionPending = false
                    if allowed {
                        self.beginMicrophoneRecording()
                    } else {
                        self.setListening(false)
                        self.showMicrophoneStatus("Microphone access denied.")
                        self.reportMicrophoneError()
                    }
                }
            }
        case .denied, .restricted:
            setListening(false)
            showMicrophoneStatus("Microphone access denied in System Settings.")
            reportMicrophoneError()
        @unknown default:
            setListening(false)
            showMicrophoneStatus("Microphone access is unavailable.")
            reportMicrophoneError()
        }
    }

    private func beginMicrophoneRecording() {
        let file = FileManager.default.temporaryDirectory
            .appendingPathComponent("ultron-overlay-\(UUID().uuidString).wav")
        let settings: [String: Any] = [
            AVFormatIDKey: kAudioFormatLinearPCM,
            AVSampleRateKey: 16_000,
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false,
            AVLinearPCMIsBigEndianKey: false
        ]
        do {
            let recorder = try AVAudioRecorder(url: file, settings: settings)
            recorder.isMeteringEnabled = true
            guard recorder.prepareToRecord(), recorder.record() else {
                try? FileManager.default.removeItem(at: file)
                showMicrophoneStatus("I couldn't start microphone recording.")
                reportMicrophoneError()
                return
            }
            audioRecorder = recorder
            microphoneFile = file
            microphoneStartedAt = ProcessInfo.processInfo.systemUptime
            lastDetectedSpeechAt = nil
            detectedSpeech = false
            setListening(true)
            setState("LISTENING")
            showMicrophoneStatus("Listening… tap the mic to send.")
            microphoneTimer?.invalidate()
            microphoneTimer = Timer.scheduledTimer(withTimeInterval: 0.12, repeats: true) { [weak self] _ in
                self?.pollMicrophoneLevel()
            }
        } catch {
            try? FileManager.default.removeItem(at: file)
            showMicrophoneStatus("I couldn't start microphone recording.")
            reportMicrophoneError()
        }
    }

    private func pollMicrophoneLevel() {
        guard let recorder = audioRecorder else { return }
        let now = ProcessInfo.processInfo.systemUptime
        recorder.updateMeters()
        if recorder.averagePower(forChannel: 0) > -38 {
            detectedSpeech = true
            lastDetectedSpeechAt = now
        }
        if now - microphoneStartedAt >= 20 {
            stopMicrophoneRecording(transcribe: true)
        } else if detectedSpeech, let lastDetectedSpeechAt, now - lastDetectedSpeechAt >= 1.4 {
            stopMicrophoneRecording(transcribe: true)
        }
    }

    private func stopMicrophoneRecording(transcribe: Bool) {
        microphoneTimer?.invalidate()
        microphoneTimer = nil
        audioRecorder?.stop()
        audioRecorder = nil
        setListening(false)
        guard let file = microphoneFile else {
            setState("READY")
            return
        }
        microphoneFile = nil
        guard transcribe else {
            try? FileManager.default.removeItem(at: file)
            showMicrophoneStatus("Recording cancelled.")
            setState("READY")
            return
        }
        uploadMicrophoneFile(file)
    }

    private func uploadMicrophoneFile(_ file: URL) {
        let fileData: Data
        do {
            fileData = try Data(contentsOf: file)
        } catch {
            try? FileManager.default.removeItem(at: file)
            showMicrophoneStatus("I couldn't read the recording.")
            reportMicrophoneError()
            return
        }
        let boundary = "UltronBoundary-\(UUID().uuidString)"
        var body = Data()
        body.append(Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"overlay.wav\"\r\nContent-Type: audio/wav\r\n\r\n".utf8))
        body.append(fileData)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        guard let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/speech/transcribe") else {
            try? FileManager.default.removeItem(at: file)
            showMicrophoneStatus("I couldn't prepare the recording for transcription.")
            reportMicrophoneError()
            return
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        request.timeoutInterval = 60
        microphoneTranscribing = true
        microphoneUploadEpoch += 1
        let epoch = microphoneUploadEpoch
        microphoneUploadFile = file
        showMicrophoneStatus("Transcribing…")
        setState("THINKING")
        microphoneUploadTask = URLSession.shared.dataTask(with: request) { [weak self] data, response, error in
            DispatchQueue.main.async {
                defer {
                    try? FileManager.default.removeItem(at: file)
                }
                guard let self, self.microphoneUploadEpoch == epoch else { return }
                self.microphoneUploadTask = nil
                self.microphoneUploadFile = nil
                self.microphoneTranscribing = false
                guard error == nil, let data, let response = response as? HTTPURLResponse,
                      (200..<300).contains(response.statusCode),
                      let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let text = payload["text"] as? String else {
                    self.showMicrophoneStatus("Transcription failed. Try again.")
                    self.setState("READY")
                    return
                }
                let prompt = text.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !prompt.isEmpty else {
                    self.showMicrophoneStatus("I didn't catch that. Try again.")
                    self.setState("READY")
                    return
                }
                self.showMicrophoneStatus("")
                self.drawerWebView.evaluateJavaScript("window.setInputText && window.setInputText(\(self.javascriptString(prompt)))")
                self.sendAsk(prompt, spoken: true)
            }
        }
        microphoneUploadTask?.resume()
    }

    private func cancelMicrophoneUpload() {
        microphoneUploadEpoch += 1
        microphoneUploadTask?.cancel()
        microphoneUploadTask = nil
        microphoneTranscribing = false
        if let file = microphoneUploadFile { try? FileManager.default.removeItem(at: file) }
        microphoneUploadFile = nil
    }

    private func setListening(_ active: Bool) {
        drawerWebView?.evaluateJavaScript("window.setListening && window.setListening(\(active ? "true" : "false"))")
    }

    private func showMicrophoneStatus(_ text: String) {
        microphoneStatusText = text
        drawerWebView?.evaluateJavaScript("window.setMicStatus && window.setMicStatus(\(javascriptString(text)))")
    }

    private func cancelReplyStream() {
        guard streaming else { return }
        streaming = false
        streamTask?.cancel()
        streamTask = nil
        streamSession?.invalidateAndCancel()
        streamSession = nil
        if audioRecorder == nil && !microphoneTranscribing { setState("READY") }
    }

    private func stopAllActivity(cancelRecording: Bool) {
        microphonePermissionPending = false
        stopSpeaking()
        cancelReplyStream()
        if audioRecorder != nil { stopMicrophoneRecording(transcribe: !cancelRecording) }
        if cancelRecording { cancelMicrophoneUpload() }
        if !microphoneTranscribing && audioRecorder == nil { setState("READY") }
    }

    @objc private func quitOverlay() {
        apiTimer?.invalidate()
        presenceTimer?.invalidate()
        stopAllActivity(cancelRecording: true)
        NSApp.terminate(nil)
    }

    private func toggleDrawer() {
        drawerOpen ? hideDrawer() : showDrawer()
    }

    private func showDrawer() {
        drawerCloseWork?.cancel()
        drawerCloseWork = nil
        drawerOpenWork?.cancel()
        drawerOpenWork = nil
        drawerOpen = true
        if !streaming && streamedText.isEmpty {
            drawerExpanded = false
            drawerWebView.evaluateJavaScript("window.setExpanded && window.setExpanded(false)")
        }
        let targetHeight = drawerExpanded ? expandedPanelHeight : compactPanelHeight
        let targetOrigin = drawerOrigin(height: targetHeight)
        let targetFrame = NSRect(origin: targetOrigin, size: NSSize(width: 340, height: targetHeight))
        let startFrame = NSRect(x: targetOrigin.x + 46, y: targetOrigin.y + 18, width: 248, height: targetHeight)

        orbWebView.evaluateJavaScript("window.setDrawerOpen && window.setDrawerOpen(true)")

        let openWork = DispatchWorkItem { [weak self] in
            guard let self, self.drawerOpen else { return }
            self.drawerOpenWork = nil
            self.drawer.setFrame(startFrame, display: false)
            self.drawer.alphaValue = 0
            NSApp.activate(ignoringOtherApps: true)
            self.drawer.makeKeyAndOrderFront(nil)
            self.drawer.makeFirstResponder(self.drawerWebView)
            self.drawerWebView.evaluateJavaScript("window.triggerDrawerReveal && window.triggerDrawerReveal(); window.focusAsk && window.focusAsk();")
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.34
                context.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1.0, 0.3, 1.0)
                self.drawer.animator().setFrame(targetFrame, display: true)
                self.drawer.animator().alphaValue = 1
            }
        }
        drawerOpenWork = openWork
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.14, execute: openWork)
    }

    private func hideDrawer() {
        guard drawerOpen else { return }
        microphonePermissionPending = false
        if audioRecorder != nil { stopMicrophoneRecording(transcribe: false) }
        showMicrophoneStatus("")
        drawerOpen = false
        drawerOpenWork?.cancel()
        drawerOpenWork = nil
        orbWebView.evaluateJavaScript("window.setDrawerOpen && window.setDrawerOpen(false)")
        let current = drawer.frame
        let endFrame = NSRect(x: current.origin.x + 36, y: current.origin.y + 14, width: max(220, current.width - 72), height: current.height)
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.drawerOpen else { return }
            self.drawer.orderOut(nil)
            if self.orbVisible { self.orbWindow.makeKeyAndOrderFront(nil) }
        }
        drawerCloseWork = work
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.22
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.4, 0.0, 1.0, 1.0)
            drawer.animator().setFrame(endFrame, display: true)
            drawer.animator().alphaValue = 0
        } completionHandler: {
            DispatchQueue.main.asyncAfter(deadline: .now(), execute: work)
        }
    }

    private func resizeDrawer(expanded: Bool) {
        drawerExpanded = expanded
        let height = expanded ? expandedPanelHeight : compactPanelHeight
        drawer.setFrame(NSRect(origin: drawerOrigin(height: height), size: NSSize(width: 340, height: height)), display: true, animate: true)
        drawerWebView.evaluateJavaScript("window.setExpanded && window.setExpanded(\(expanded ? "true" : "false"))")
    }

    private func drawerOrigin(height: CGFloat) -> NSPoint {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        let orb = orbWindow?.frame ?? NSRect(origin: currentPosition, size: orbSize)
        return NSPoint(
            x: min(max(orb.midX - 170, visible.minX), visible.maxX - 340),
            y: min(max(orb.minY - height - 9, visible.minY), visible.maxY - height)
        )
    }

    private func orbMoved(_ point: NSPoint, finished: Bool) {
        let delta = NSPoint(x: point.x - currentPosition.x, y: point.y - currentPosition.y)
        currentPosition = point
        if drawerOpen {
            drawer.setFrameOrigin(NSPoint(x: drawer.frame.minX + delta.x, y: drawer.frame.minY + delta.y))
            clampDrawer()
        }
        if finished { savePreferences() }
    }

    private func clampDrawer() {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        let frame = drawer.frame
        drawer.setFrameOrigin(NSPoint(
            x: min(max(frame.minX, visible.minX), visible.maxX - frame.width),
            y: min(max(frame.minY, visible.minY), visible.maxY - frame.height)
        ))
    }

    private func clamp(_ point: NSPoint) -> NSPoint {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        return NSPoint(
            x: min(max(point.x, visible.minX), visible.maxX - orbSize.width),
            y: min(max(point.y, visible.minY), visible.maxY - orbSize.height)
        )
    }

    private func restoredPosition() -> NSPoint {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        let fallback = NSPoint(x: visible.maxX - orbSize.width - 24, y: visible.maxY - orbSize.height - 28)
        guard let object = try? JSONSerialization.jsonObject(with: Data(contentsOf: positionURL)) as? [String: Any] else {
            return clamp(fallback)
        }
        if let point = object["position"] as? [NSNumber], point.count == 2 {
            return clamp(NSPoint(x: point[0].doubleValue, y: point[1].doubleValue))
        }
        return clamp(fallback)
    }

    private func restorePreferences() {
        guard let data = try? Data(contentsOf: positionURL),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        if let savedTheme = object["theme"] as? String, ["crimson", "amber", "cyan"].contains(savedTheme) {
            theme = savedTheme
        }
        if let savedVoice = object["voiceReplies"] as? Bool {
            voiceReplies = savedVoice
        }
        if let savedBackdrop = object["dashboardBackdrop"] as? String {
            dashboardBackdrop = ["clear", "frosted", "solid"].contains(savedBackdrop) ? savedBackdrop : "frosted"
        } else if let savedGlass = object["dashboardGlass"] as? Bool {
            dashboardBackdrop = savedGlass ? "frosted" : "solid"
        }
        if let savedFloating = object["dashboardFloating"] as? Bool {
            dashboardFloating = savedFloating
        }
        if let savedFrame = object["dashboardFrame"] as? [NSNumber], savedFrame.count == 4 {
            let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
            let width = min(max(760, CGFloat(savedFrame[2].doubleValue)), visible.width)
            let height = min(max(520, CGFloat(savedFrame[3].doubleValue)), visible.height)
            let x = min(max(CGFloat(savedFrame[0].doubleValue), visible.minX), visible.maxX - width)
            let y = min(max(CGFloat(savedFrame[1].doubleValue), visible.minY), visible.maxY - height)
            dashboardFrame = NSRect(x: x, y: y, width: width, height: height)
        } else {
            dashboardFrame = defaultDashboardFrame()
        }
    }

    private func defaultDashboardFrame() -> NSRect {
        let visible = NSScreen.main?.visibleFrame ?? NSScreen.screens[0].visibleFrame
        let width = max(760, min(1160, visible.width - 48))
        let height = max(520, min(760, visible.height - 48))
        return NSRect(x: visible.midX - width / 2, y: visible.midY - height / 2, width: width, height: height)
    }

    private func restoredDashboardFrame() -> NSRect {
        dashboardFrame == NSRect(x: 0, y: 0, width: 1160, height: 760)
            ? defaultDashboardFrame()
            : dashboardFrame
    }

    private func savePreferences() {
        try? FileManager.default.createDirectory(at: positionURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let object: [String: Any] = [
            "position": [currentPosition.x, currentPosition.y],
            "theme": theme,
            "voiceReplies": voiceReplies,
            "dashboardFrame": [dashboardFrame.origin.x, dashboardFrame.origin.y, dashboardFrame.width, dashboardFrame.height],
            "dashboardBackdrop": dashboardBackdrop,
            "dashboardFloating": dashboardFloating
        ]
        if let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]) {
            try? data.write(to: positionURL, options: .atomic)
        }
    }

    private func loadHistories() {
        guard let data = try? Data(contentsOf: historyURL),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: [[String: String]]] else { return }
        for key in ["ultron", "vision"] {
            if let entries = object[key] {
                histories[key] = Array(entries.suffix(12))
            }
        }
    }

    private func saveHistories() {
        try? FileManager.default.createDirectory(at: historyURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let trimmed: [String: [[String: String]]] = [
            "ultron": Array((histories["ultron"] ?? []).suffix(12)),
            "vision": Array((histories["vision"] ?? []).suffix(12))
        ]
        if let data = try? JSONSerialization.data(withJSONObject: trimmed, options: [.sortedKeys]) {
            try? data.write(to: historyURL, options: .atomic)
        }
    }

    private func postHistoryTurn(prompt: String, reply: String) {
        guard let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/history") else { return }
        let now = Date().timeIntervalSince1970
        let entries: [[String: Any]] = [
            ["id": "macos-overlay-\(UUID().uuidString)", "ts": now, "role": "user", "text": prompt, "from": "pc"],
            ["id": "macos-overlay-\(UUID().uuidString)", "ts": now + 0.001, "role": "ultron", "text": reply, "from": "pc"]
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: ["entries": entries]) else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        URLSession.shared.dataTask(with: request).resume()
    }

    private func setTheme(_ value: String, morph: Bool = false) {
        let previousPersona = personaKey
        let safeValue = ["crimson", "amber", "cyan"].contains(value) ? value : "crimson"
        if safeValue != theme {
            stopSpeaking()
            cancelReplyStream()
        }
        theme = safeValue
        savePreferences()
        if previousPersona != personaKey {
            streamedText = ""
            drawerExpanded = false
            drawerWebView.evaluateJavaScript("window.setExpanded && window.setExpanded(false)")
        }
        if morph {
            orbWebView.evaluateJavaScript("window.triggerMorph && window.triggerMorph('\(safeValue)')")
        } else {
            orbWebView.evaluateJavaScript("window.setTheme && window.setTheme('\(safeValue)')")
        }
        drawerWebView.evaluateJavaScript("window.setTheme && window.setTheme('\(safeValue)')")
        statusItem.button?.contentTintColor = statusTintColor()
        statusItem.menu = makeMenu(contextMenu: false)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let mode = webView === orbWebView ? "orb" : "drawer"
        webView.evaluateJavaScript("window.setMode && window.setMode('\(mode)')")
        webView.evaluateJavaScript("window.setTheme && window.setTheme('\(theme)')")
        let currentState = audioRecorder != nil ? "LISTENING" : (audioPlayer != nil ? "SPEAKING" : ((streaming || microphoneTranscribing) ? "THINKING" : "READY"))
        webView.evaluateJavaScript("window.setState && window.setState('\(currentState)')")
        webView.evaluateJavaScript("window.setListening && window.setListening(\(audioRecorder != nil ? "true" : "false"))")
        webView.evaluateJavaScript("window.setMicStatus && window.setMicStatus(\(javascriptString(microphoneStatusText)))")
        if webView === drawerWebView && drawerOpen {
            drawer.makeKeyAndOrderFront(nil)
            drawer.makeFirstResponder(drawerWebView)
            drawerWebView.evaluateJavaScript("window.focusAsk && window.focusAsk()")
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        switch action {
        case "ask":
            if let prompt = body["prompt"] as? String { sendAsk(prompt, spoken: false) }
        case "toggleMic":
            toggleMicrophone()
        case "stop":
            stopAllActivity(cancelRecording: true)
            showMicrophoneStatus("Stopped.")
        case "escape":
            if microphonePermissionPending {
                microphonePermissionPending = false
                showMicrophoneStatus("Microphone request cancelled.")
                hideDrawer()
            } else if audioRecorder != nil {
                stopMicrophoneRecording(transcribe: false)
            } else if microphoneTranscribing {
                stopAllActivity(cancelRecording: true)
            } else if streaming || speechBusy {
                stopAllActivity(cancelRecording: true)
            } else {
                hideDrawer()
            }
        case "close":
            hideDrawer()
        case "openHud":
            showDashboard()
        default:
            break
        }
    }

    private static let directOpenHudCommands: Set<String> = [
        "open hud",
        "show hud",
        "open ultron",
        "open ultron hud",
        "open dashboard",
        "open ultron dashboard",
        "show dashboard",
        "show ultron dashboard",
    ]

    private func isDirectOpenHudCommand(_ raw: String) -> Bool {
        var normalized = raw
            .lowercased()
            .components(separatedBy: .whitespacesAndNewlines)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
        while let last = normalized.last, ".!?".contains(last) {
            normalized.removeLast()
        }
        normalized = normalized.trimmingCharacters(in: .whitespacesAndNewlines)
        return Self.directOpenHudCommands.contains(normalized)
    }

    private func sendAsk(_ rawPrompt: String, spoken: Bool = false) {
        let prompt = rawPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else { return }
        if isDirectOpenHudCommand(prompt) {
            showDashboard()
            return
        }
        stopSpeaking()
        cancelReplyStream()
        if audioRecorder != nil { stopMicrophoneRecording(transcribe: false) }
        cancelMicrophoneUpload()
        streaming = true
        streamedBytes = Data()
        streamedText = ""
        let persona = personaKey
        activeRequestPersona = persona
        activeRequestPrompt = prompt
        showMicrophoneStatus("")
        prepareSpeechReply()
        var personaHistory = histories[persona] ?? []
        personaHistory.append(["role": "user", "content": prompt])
        personaHistory = Array(personaHistory.suffix(12))
        histories[persona] = personaHistory
        saveHistories()
        var messages: [[String: String]] = []
        if persona == "vision" {
            messages.append([
                "role": "system",
                "content": systemPrompt(for: persona)
            ])
        }
        messages.append(contentsOf: personaHistory)
        resizeDrawer(expanded: true)
        evaluate(drawerWebView, "window.beginReply && window.beginReply()")
        setState("THINKING")

        guard let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/reply/stream"),
              let body = try? JSONSerialization.data(withJSONObject: [
                "conversation_id": "macos-overlay-\(persona)", "messages": messages, "spoken": false
              ]) else {
            setState("OFFLINE")
            streaming = false
            evaluate(drawerWebView, "window.setReply && window.setReply('Could not prepare the request.')")
            return
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        let session = URLSession(configuration: .default, delegate: self, delegateQueue: .main)
        streamSession = session
        streamTask = session.dataTask(with: request)
        streamTask?.resume()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard session === streamSession, dataTask === streamTask else {
            completionHandler(.cancel)
            return
        }
        guard let response = response as? HTTPURLResponse, (200..<300).contains(response.statusCode) else {
            completionHandler(.cancel)
            let label = personaName(for: activeRequestPersona)
            evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString("\(label) could not reach its brain. Check the local API and try again.")))")
            streaming = false
            stopSpeaking()
            setState("OFFLINE")
            return
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard session === streamSession, dataTask === streamTask else { return }
        streamedBytes.append(data)
        streamedText = String(decoding: streamedBytes, as: UTF8.self)
        setState(audioPlayer != nil ? "SPEAKING" : "THINKING")
        evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString(streamedText)))")
        appendSpeechText(streamedText)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard session === streamSession, task === streamTask else { return }
        if error != nil {
            let label = personaName(for: activeRequestPersona)
            evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString("\(label) could not reach its brain. Check the local API and try again.")))")
            streaming = false
            stopSpeaking()
            setState("OFFLINE")
            return
        }
        var personaHistory = histories[activeRequestPersona] ?? []
        personaHistory.append(["role": "assistant", "content": streamedText])
        histories[activeRequestPersona] = Array(personaHistory.suffix(12))
        saveHistories()
        let completedText = streamedText
        let completedPersona = activeRequestPersona
        postHistoryTurn(prompt: activeRequestPrompt, reply: completedText)
        evaluate(drawerWebView, "window.finishReply && window.finishReply()")
        streaming = false
        streamSession?.finishTasksAndInvalidate()
        streamSession = nil
        streamTask = nil
        activeRequestPersona = completedPersona
        if voiceReplies && !completedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            appendSpeechText(completedText, flush: true)
        } else {
            setState("READY")
        }
    }

    private func pollPresence() {
        guard let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/presence") else { return }
        URLSession.shared.dataTask(with: url) { [weak self] data, response, error in
            guard let self else { return }
            guard error == nil, let data, let response = response as? HTTPURLResponse, response.statusCode == 200,
                  let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let presence = object["state"] as? String else {
                DispatchQueue.main.async { if !self.overlayBusy { self.setState("OFFLINE") } }
                return
            }
            DispatchQueue.main.async {
                if !self.overlayBusy {
                    let state: String
                    switch presence {
                    case "thinking": state = "THINKING"
                    case "speaking": state = "SPEAKING"
                    case "hearing": state = "LISTENING"
                    default: state = "READY"
                    }
                    self.setState(state, reportPresence: false)
                }
            }
        }.resume()
    }

    private func reportMicrophoneError() {
        setState("READY", reportPresence: false)
        reportedPresence = "error"
        postPresence(force: true)
    }

    private func setState(_ state: String, reportPresence: Bool = true) {
        let safe = ["READY", "THINKING", "SPEAKING", "LISTENING", "OFFLINE"].contains(state) ? state : "READY"
        orbWebView?.evaluateJavaScript("window.setState && window.setState('\(safe)')")
        drawerWebView?.evaluateJavaScript("window.setState && window.setState('\(safe)')")
        guard reportPresence, safe != "OFFLINE" else { return }
        let presence = ["READY": "idle", "THINKING": "thinking", "SPEAKING": "speaking", "LISTENING": "hearing"][safe] ?? "idle"
        if presence != reportedPresence {
            reportedPresence = presence
            postPresence(force: true)
        }
    }

    private func postPresence(force: Bool = false) {
        guard force, let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/presence"),
              let body = try? JSONSerialization.data(withJSONObject: ["state": reportedPresence.isEmpty ? "idle" : reportedPresence]) else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        URLSession.shared.dataTask(with: request).resume()
    }

    private func evaluate(_ webView: WKWebView, _ script: String) {
        webView.evaluateJavaScript(script)
    }

    private func javascriptString(_ text: String) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: [text]),
              let encoded = String(data: data, encoding: .utf8) else { return "\"\"" }
        return String(encoded.dropFirst().dropLast())
    }
}

@main
struct OverlayMain {
    @MainActor
    static func main() {
        let args = CommandLine.arguments
        if args.contains("--help") || args.contains("-h") {
            print("Usage: ultron-overlay --api-port <port> --frontend-port <port> --html-path <path> [--open-dashboard]")
            return
        }
        func option(_ name: String, default fallback: String) -> String {
            guard let index = args.firstIndex(of: name), args.indices.contains(index + 1) else { return fallback }
            return args[index + 1]
        }
        let apiPort = Int(option("--api-port", default: "8010")) ?? 8010
        let frontendPort = Int(option("--frontend-port", default: "5180")) ?? 5180
        let htmlURL = URL(fileURLWithPath: option("--html-path", default: "macos_overlay_hud.html"))
        let openDashboard = args.contains("--open-dashboard")
        let application = NSApplication.shared
        application.setActivationPolicy(openDashboard ? .regular : .accessory)
        let delegate = OverlayController(
            apiPort: apiPort,
            frontendPort: frontendPort,
            htmlURL: htmlURL,
            openDashboardOnLaunch: openDashboard
        )
        application.delegate = delegate
        application.run()
    }
}
