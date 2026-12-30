import AppKit
import AVFoundation
import Foundation
import WebKit

private let orbSize = NSSize(width: 230, height: 230)
private let compactPanelHeight: CGFloat = 68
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
    var statusItem: NSStatusItem!
    var apiTimer: Timer?
    var theme = "crimson"
    var drawerOpen = false
    var drawerOpenWork: DispatchWorkItem?
    var drawerCloseWork: DispatchWorkItem?
    var drawerExpanded = false
    var orbVisible = true
    var streaming = false
    var voiceReplies = true
    var histories: [String: [[String: String]]] = ["ultron": [], "vision": []]
    var activeRequestPersona = "ultron"
    var streamSession: URLSession?
    var streamTask: URLSessionDataTask?
    var speakTask: URLSessionDataTask?
    var audioPlayer: AVAudioPlayer?
    var streamedBytes = Data()
    var streamedText = ""
    var currentPosition = NSPoint(x: 0, y: 0)

    private var personaKey: String { theme == "crimson" ? "ultron" : "vision" }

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

    init(apiPort: Int, frontendPort: Int, htmlURL: URL) {
        self.apiPort = apiPort
        self.frontendPort = frontendPort
        self.htmlURL = htmlURL
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        restorePreferences()
        loadHistories()
        createOrbWindow()
        createDrawer()
        createStatusItem()
        orbWindow.makeKeyAndOrderFront(nil)
        pollPresence()
        apiTimer = Timer.scheduledTimer(withTimeInterval: 1.2, repeats: true) { [weak self] _ in
            self?.pollPresence()
        }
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
        drawer.hasShadow = true
        drawer.isReleasedWhenClosed = false

        let effect = NSVisualEffectView(frame: drawer.contentView?.bounds ?? .zero)
        effect.material = .hudWindow
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 18
        effect.layer?.masksToBounds = true
        effect.layer?.borderWidth = 1.0
        effect.layer?.borderColor = NSColor(white: 1.0, alpha: 0.12).cgColor
        effect.autoresizingMask = [.width, .height]
        drawer.contentView = effect
        drawer.alphaValue = 0
        drawer.onResignKey = { [weak self] in
            guard let self, self.drawerOpen else { return }
            DispatchQueue.main.async { [weak self] in self?.hideDrawer() }
        }

        drawerWebView = makeWebView(frame: effect.bounds)
        drawerWebView.autoresizingMask = [.width, .height]
        effect.addSubview(drawerWebView)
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
        menu.addItem(withTitle: "Open Ultron HUD", action: #selector(openHUD), keyEquivalent: "")
        menu.addItem(withTitle: "Reset Position", action: #selector(resetPosition), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Overlay", action: #selector(quitOverlay), keyEquivalent: "")
        for item in menu.items where item.action != nil { item.target = self }
        for item in themeMenu.items { item.target = self }
        return menu
    }

    private func showOrbMenu(_ event: NSEvent) {
        let menu = makeMenu(contextMenu: true)
        menu.popUp(positioning: nil, at: event.locationInWindow, in: orbWindow.contentView)
    }

    @objc private func toggleOrb() {
        orbVisible.toggle()
        if orbVisible {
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
        speakTask?.cancel()
        speakTask = nil
        if let player = audioPlayer {
            player.stop()
            audioPlayer = nil
        }
        if !streaming { setState("READY") }
    }

    private func spokenText(from raw: String) -> String {
        var text = raw.replacingOccurrences(of: "```[\\s\\S]*?```", with: "", options: .regularExpression)
        text = text.replacingOccurrences(of: "[*_`#]", with: "", options: .regularExpression)
        text = text.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
        text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return String(text.prefix(1200))
    }

    private func speakReply(_ rawText: String, persona: String) {
        let clean = spokenText(from: rawText)
        guard voiceReplies, !clean.isEmpty,
              let url = URL(string: "http://127.0.0.1:\(apiPort)/v1/ultron/speak"),
              let body = try? JSONSerialization.data(withJSONObject: ["text": clean, "persona": persona]) else {
            if !streaming { setState("READY") }
            return
        }
        stopSpeaking()
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        let task = URLSession.shared.dataTask(with: request) { [weak self] data, response, error in
            DispatchQueue.main.async {
                guard let self else { return }
                self.speakTask = nil
                guard error == nil, let data, !data.isEmpty,
                      let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                      self.voiceReplies, !self.streaming else {
                    if !self.streaming { self.setState("READY") }
                    return
                }
                do {
                    let player = try AVAudioPlayer(data: data)
                    player.delegate = self
                    self.audioPlayer = player
                    self.setState("SPEAKING")
                    if !player.play() {
                        self.audioPlayer = nil
                        self.setState("READY")
                    }
                } catch {
                    self.audioPlayer = nil
                    self.setState("READY")
                }
            }
        }
        speakTask = task
        task.resume()
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.audioPlayer === player { self.audioPlayer = nil }
            if !self.streaming { self.setState("READY") }
        }
    }

    @objc private func quitOverlay() {
        apiTimer?.invalidate()
        stopSpeaking()
        streamTask?.cancel()
        streamSession?.invalidateAndCancel()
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
    }

    private func savePreferences() {
        try? FileManager.default.createDirectory(at: positionURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let object: [String: Any] = ["position": [currentPosition.x, currentPosition.y], "theme": theme, "voiceReplies": voiceReplies]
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

    private func setTheme(_ value: String, morph: Bool = false) {
        let previousPersona = personaKey
        let safeValue = ["crimson", "amber", "cyan"].contains(value) ? value : "crimson"
        theme = safeValue
        savePreferences()
        if !streaming && previousPersona != personaKey {
            stopSpeaking()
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
        webView.evaluateJavaScript("window.setState && window.setState('READY')")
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
            if let prompt = body["prompt"] as? String { sendAsk(prompt) }
        case "close":
            hideDrawer()
        case "openHud":
            openHUD()
        default:
            break
        }
    }

    private func sendAsk(_ rawPrompt: String) {
        let prompt = rawPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty, !streaming else { return }
        stopSpeaking()
        streaming = true
        streamedBytes = Data()
        streamedText = ""
        let persona = personaKey
        activeRequestPersona = persona
        var personaHistory = histories[persona] ?? []
        personaHistory.append(["role": "user", "content": prompt])
        personaHistory = Array(personaHistory.suffix(12))
        histories[persona] = personaHistory
        saveHistories()
        var messages: [[String: String]] = [[
            "role": "system",
            "content": systemPrompt(for: persona)
        ]]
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
        guard let response = response as? HTTPURLResponse, (200..<300).contains(response.statusCode) else {
            completionHandler(.cancel)
            let label = personaName(for: activeRequestPersona)
            evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString("\(label) could not reach its brain. Check the local API and try again.")))")
            streaming = false
            setState("OFFLINE")
            return
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        streamedBytes.append(data)
        streamedText = String(decoding: streamedBytes, as: UTF8.self)
        setState("SPEAKING")
        evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString(streamedText)))")
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if error != nil {
            let label = personaName(for: activeRequestPersona)
            evaluate(drawerWebView, "window.setReply && window.setReply(\(javascriptString("\(label) could not reach its brain. Check the local API and try again.")))")
            setState("OFFLINE")
            streaming = false
            return
        }
        var personaHistory = histories[activeRequestPersona] ?? []
        personaHistory.append(["role": "assistant", "content": streamedText])
        histories[activeRequestPersona] = Array(personaHistory.suffix(12))
        saveHistories()
        let completedText = streamedText
        let completedPersona = activeRequestPersona
        evaluate(drawerWebView, "window.finishReply && window.finishReply()")
        streaming = false
        streamSession?.finishTasksAndInvalidate()
        streamSession = nil
        streamTask = nil
        if voiceReplies && !completedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            speakReply(completedText, persona: completedPersona)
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
                DispatchQueue.main.async { if !self.streaming { self.setState("OFFLINE") } }
                return
            }
            DispatchQueue.main.async {
                if !self.streaming {
                    let state = ["thinking", "speaking"].contains(presence) ? presence.uppercased() : "READY"
                    self.setState(state)
                }
            }
        }.resume()
    }

    private func setState(_ state: String) {
        let safe = ["READY", "THINKING", "SPEAKING", "OFFLINE"].contains(state) ? state : "READY"
        orbWebView?.evaluateJavaScript("window.setState && window.setState('\(safe)')")
        drawerWebView?.evaluateJavaScript("window.setState && window.setState('\(safe)')")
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
            print("Usage: ultron-overlay --api-port <port> --frontend-port <port> --html-path <path>")
            return
        }
        func option(_ name: String, default fallback: String) -> String {
            guard let index = args.firstIndex(of: name), args.indices.contains(index + 1) else { return fallback }
            return args[index + 1]
        }
        let apiPort = Int(option("--api-port", default: "8010")) ?? 8010
        let frontendPort = Int(option("--frontend-port", default: "5180")) ?? 5180
        let htmlURL = URL(fileURLWithPath: option("--html-path", default: "macos_overlay_hud.html"))
        let application = NSApplication.shared
        application.setActivationPolicy(.accessory)
        let delegate = OverlayController(apiPort: apiPort, frontendPort: frontendPort, htmlURL: htmlURL)
        application.delegate = delegate
        application.run()
    }
}
