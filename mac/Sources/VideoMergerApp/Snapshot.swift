#if DEBUG
import AppKit
import SwiftUI
import VideoMergerCore

/// Development only. Drives the app from environment variables and writes PNGs of its window:
/// VIDEOMERGER_OPEN=folder VIDEOMERGER_SHOTS="4=/tmp/a.png,save,9=/tmp/b.png,quit"
@MainActor
enum Snapshot {
    private static var settings: NSWindow?

    static func run(_ model: AppModel) {
        let environment = ProcessInfo.processInfo.environment
        guard let shots = environment["VIDEOMERGER_SHOTS"] else { return }
        if let folder = environment["VIDEOMERGER_OPEN"] { model.open(URL(fileURLWithPath: folder)) }
        Task {
            for step in shots.split(separator: ",").map(String.init) {
                let parts = step.split(separator: "=", maxSplits: 1).map(String.init)
                switch parts[0] {
                case "light": NSApp.appearance = NSAppearance(named: .aqua)
                case "save": model.save()
                case "settings":
                    let window = NSWindow(contentViewController: NSHostingController(rootView: SettingsView().environment(model)))
                    window.title = "Settings"
                    window.makeKeyAndOrderFront(nil)
                    settings = window
                case "die": exit(0)
                case "send": model.plan?.day(parts[1]).map { model.savedVideos($0) }?.forEach { model.uploader?.add($0, privacy: model.privacy) }
                case "connect":
                    let request = SignInRequest(clientID: "1-fake.apps.googleusercontent.com")
                    try? await model.uploader?.finishSignIn(request, callback: URL(string: "\(request.redirect)?code=c&state=\(request.state)")!)
                case "uploads": model.showingUploads = true
                case "uploaded": while model.isUploading { try? await Task.sleep(for: .seconds(0.2)) }
                case "nosummary": model.summary = nil
                case "stop": model.stop()
                case "select": model.selected = parts[1]
                case "combine": model.plan?.day(parts[1]).map { model.setCombined($0, true) }
                case "beside": model.plan?.day(parts[1]).map { model.setBeside($0, true) }
                case "leaveout": (model.plan?.days.flatMap(\.clips).first { $0.name == parts[1] }).map { model.setLeftOut($0, true) }
                case "summary": while model.summary == nil { try? await Task.sleep(for: .seconds(0.2)) }
                case "quit":
                    model.summary = nil
                    try? await Task.sleep(for: .seconds(1))
                    NSApp.terminate(nil)
                default:
                    try? await Task.sleep(for: .seconds(Double(parts[0]) ?? 1))
                    if parts.count > 1 { capture(parts[1]) }
                }
            }
        }
    }

    private static func capture(_ path: String) {
        guard let main = NSApp.windows.first(where: { $0.isVisible && $0.frame.width > 400 }) else { return }
        let popover = NSApp.windows.first { $0.isVisible && $0.className.contains("Popover") }
        let window = settings ?? popover ?? main.attachedSheet ?? main
        // cacheDisplay leaves the glass sidebar blank, and the SDK hides this call. An app may read its own windows.
        typealias WindowImage = @convention(c) (CGRect, UInt32, UInt32, UInt32) -> Unmanaged<CGImage>?
        guard let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "CGWindowListCreateImage"),
              let image = unsafeBitCast(symbol, to: WindowImage.self)(.null, 1 << 3, UInt32(window.windowNumber), 1 << 0)
        else { return }
        let rep = NSBitmapImageRep(cgImage: image.takeRetainedValue())
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }
}
#endif
