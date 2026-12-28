import SwiftUI
import VideoMergerCore

@main
struct VideoMergerApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @State private var model = AppModel()

    var body: some Scene {
        Window("VideoMerger", id: "main") {
            ContentView()
                .environment(model)
                .frame(minWidth: 780, minHeight: 500)
                .onAppear {
                    delegate.model = model
                    #if DEBUG
                    Snapshot.run(model)
                    #endif
                }
        }
        .defaultSize(width: 1080, height: 720)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("Open Folder…", action: model.chooseSource)
                    .keyboardShortcut("o")
                    .disabled(model.isSaving)
                Menu("Open Recent") {
                    ForEach(model.recents, id: \.self) { path in
                        Button(URL(fileURLWithPath: path).lastPathComponent) { model.open(URL(fileURLWithPath: path)) }
                    }
                    Divider()
                    Button("Clear Menu", action: model.forgetRecents)
                }
                .disabled(model.isSaving || model.recents.isEmpty)
                Divider()
                Button("Close Folder", action: model.close)
                    .keyboardShortcut("w", modifiers: [.command, .shift])
                    .disabled(model.isSaving || model.source == nil)
                Button("Reload Folder", action: model.reload)
                    .keyboardShortcut("r")
                    .disabled(model.isSaving || model.source == nil)
            }
            CommandGroup(replacing: .saveItem) {
                Button("Save to Drive", action: model.save)
                    .keyboardShortcut("s")
                    .disabled(!model.canSave)
            }
        }

        Settings {
            SettingsView().environment(model)
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    var model: AppModel?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate()
    }

    /// Closing the window during a save or upload keeps going. Clicking the Dock icon brings it back.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        !(model?.isSaving ?? false) && !(model?.isUploading ?? false)
    }

    /// Folders dropped on the Dock icon.
    func application(_ application: NSApplication, open urls: [URL]) {
        if let url = urls.first { model?.open(url) }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let model, model.isSaving || model.isUploading else { return .terminateNow }
        let alert = NSAlert()
        if !model.isSaving {
            alert.messageText = "Videos are still uploading to YouTube"
            alert.informativeText = "If you quit now, they continue where they left off the next time you open VideoMerger."
            alert.addButton(withTitle: "Keep Uploading")
            alert.addButton(withTitle: "Quit")
            return alert.runModal() == .alertFirstButtonReturn ? .terminateCancel : .terminateNow
        }
        alert.messageText = "Stop saving and quit?"
        alert.informativeText = "Finished videos stay on the drive. The one in progress is removed, and you can save it again later. Your original clips are untouched."
        alert.addButton(withTitle: "Keep Saving")
        alert.addButton(withTitle: "Stop and Quit")
        return alert.runModal() == .alertFirstButtonReturn ? .terminateCancel : .terminateNow
    }

    func applicationWillTerminate(_ notification: Notification) {
        model?.shutDown()
    }
}

struct SettingsView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        Form {
            LabeledContent("Save videos to") {
                VStack(alignment: .trailing, spacing: 6) {
                    Text(model.archive)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.trailing)
                        .textSelection(.enabled)
                    HStack {
                        if model.archive != AppModel.defaultArchive {
                            Button("Use Default") { model.archive = AppModel.defaultArchive }
                        }
                        Button("Change…", action: model.chooseArchive)
                    }
                }
            }
            .disabled(model.isSaving)
            Picker("When combining formats", selection: $model.fast) {
                Text("Faster").tag(true)
                Text("Best quality, much slower").tag(false)
            }
            .disabled(model.isSaving)
            if let uploader = model.uploader {
                Section("YouTube") {
                    LabeledContent(uploader.channel?.name ?? "Not connected") {
                        if uploader.connected {
                            Button("Disconnect", action: model.disconnectYouTube)
                        } else {
                            Button("Connect…", action: model.connectYouTube).disabled(model.connecting)
                        }
                    }
                    Picker("Who can watch new uploads", selection: $model.privacy) {
                        Text("Private, only you").tag(Privacy.private)
                        Text("Unlisted, anyone with the link").tag(Privacy.unlisted)
                    }
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 520)
        .fixedSize(horizontal: false, vertical: true)
    }
}
