import SwiftUI
import VideoMergerCore

/// The toolbar button for YouTube. It opens the list of uploads.
struct UploadsButton: View {
    @Environment(AppModel.self) private var model
    let uploader: Uploader

    var body: some View {
        Button { model.showingUploads.toggle() } label: {
            Label(title, systemImage: icon).labelStyle(.titleAndIcon).monospacedDigit()
        }
        .help("YouTube uploads")
        .popover(isPresented: Bindable(model).showingUploads, arrowEdge: .bottom) { UploadsList(uploader: uploader) }
    }

    private var title: String {
        if !uploader.connected { return "YouTube" }
        if uploader.pause == .signIn { return "Sign in to YouTube" }
        if uploader.active { return uploader.pause == nil ? "Uploading \(Int(uploader.progress * 100))%" : "Upload waiting" }
        let count = uploader.needsAttention.count
        return count > 0 ? "\(Format.count(count, "upload")) to check" : "YouTube"
    }

    private var icon: String {
        if uploader.pause == .signIn || !uploader.needsAttention.isEmpty { return "exclamationmark.triangle" }
        return uploader.active ? "arrow.up.circle" : "play.rectangle"
    }
}

private struct UploadsList: View {
    @Environment(AppModel.self) private var model
    let uploader: Uploader

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let channel = uploader.channel {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(channel.name).font(.headline)
                        Text("New videos are \(model.privacy == .private ? "private. Only you can watch them." : "unlisted. Anyone with the link can watch.")")
                            .font(.callout).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if uploader.uploads.contains(where: { $0.state == .done }) {
                        Button("Clear Finished", action: uploader.clearFinished).buttonStyle(.link)
                    }
                }
                .padding(16)
                if let pause { banner(pause) }
                Divider()
                if uploader.uploads.isEmpty {
                    Text("Videos you save will show up here.").foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity).padding(28)
                } else {
                    ScrollView {
                        VStack(spacing: 0) {
                            ForEach(uploader.uploads.reversed()) { UploadRow(uploader: uploader, upload: $0) }
                        }
                        .padding(.vertical, 6)
                    }
                    .frame(maxHeight: 340)
                    .fixedSize(horizontal: false, vertical: uploader.uploads.count < 6)
                }
            } else {
                ConnectPrompt().padding(20)
            }
        }
        .frame(width: 380)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var pause: String? {
        switch uploader.pause {
        case .drive(let name): "Waiting for \(name). Plug it in to continue."
        case .internet: "Waiting for the internet. This continues by itself."
        case .limit: "YouTube’s daily limit was reached. This continues by itself, usually within a day."
        case .signIn: "Google needs you to sign in again."
        case nil: nil
        }
    }

    private func banner(_ text: String) -> some View {
        HStack {
            Text(text).font(.callout).fixedSize(horizontal: false, vertical: true)
            Spacer()
            if uploader.pause == .signIn {
                Button("Sign In", action: model.connectYouTube).disabled(model.connecting)
            }
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 14)
    }
}

private struct UploadRow: View {
    let uploader: Uploader
    let upload: Upload

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Text(upload.title).fontWeight(.medium)
                Spacer()
                Text(status).font(.callout).foregroundStyle(.secondary).monospacedDigit()
                if let link = upload.link { Button("Open") { NSWorkspace.shared.open(link) }.buttonStyle(.link).font(.callout) }
            }
            if upload.state == .waiting, upload.sent > 0 || uploader.current == upload.id {
                ProgressView(value: upload.progress).accessibilityLabel(upload.title)
            }
            if let message = upload.message {
                Text(message).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            if upload.state == .held || upload.state == .failed {
                HStack(spacing: 14) {
                    Button(upload.state == .held ? "Upload Anyway" : "Try Again") { uploader.retry(upload.id) }
                    Button(upload.state == .held ? "Skip" : "Dismiss") { uploader.remove(upload.id) }
                }
                .buttonStyle(.link)
                .font(.callout)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 7)
        .contextMenu {
            Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: upload.path)]) }
            if upload.state == .waiting { Button("Don’t Upload") { uploader.remove(upload.id) } }
        }
    }

    private var status: String { Self.text(upload) }

    static func text(_ upload: Upload) -> String {
        switch upload.state {
        case .waiting: upload.sent > 0 ? "\(Int(upload.progress * 100))% of \(Format.size(upload.size))" : "Waiting"
        case .held: "Already there?"
        case .failed: "Not uploaded"
        case .done: upload.processed ? "On YouTube, \(upload.privacy.rawValue)" : "Uploaded, processing"
        }
    }
}

struct ConnectPrompt: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Upload to YouTube too").font(.headline)
            Text("After each video is saved to the drive, it goes to your YouTube channel as \(model.privacy == .private ? "a private" : "an unlisted") video. You only sign in once.")
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Button(model.connecting ? "Finish in Your Browser" : "Connect YouTube…", action: model.connectYouTube)
                .disabled(model.connecting)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// On a day that is already on the drive: send it to YouTube, or show how that went.
struct SavedDayUploads: View {
    @Environment(AppModel.self) private var model
    let uploader: Uploader
    let day: Plan.Day

    var body: some View {
        let paths = model.savedVideos(day)
        let missing = paths.filter { uploader.upload(for: $0) == nil && FileManager.default.fileExists(atPath: $0) }
        VStack(alignment: .leading, spacing: 8) {
            ForEach(paths, id: \.self) { path in
                if let upload = uploader.upload(for: path) {
                    HStack(spacing: 8) {
                        Text(URL(fileURLWithPath: path).lastPathComponent).fontWeight(.medium)
                        Text(UploadRow.text(upload)).foregroundStyle(.secondary).monospacedDigit()
                        if let link = upload.link { Button("Open") { NSWorkspace.shared.open(link) }.buttonStyle(.link) }
                    }
                }
            }
            if !missing.isEmpty {
                Button("Upload \(missing.count == 1 ? "This Video" : "\(missing.count) Videos") to YouTube") {
                    missing.forEach { uploader.add($0, privacy: model.privacy) }
                }
            }
        }
    }
}
