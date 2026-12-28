import SwiftUI
import VideoMergerCore

struct ContentView: View {
    @Environment(AppModel.self) private var model
    @State private var dropping = false

    var body: some View {
        @Bindable var model = model
        Group {
            if model.engineMissing {
                ContentUnavailableView("VideoMerger is incomplete", systemImage: "exclamationmark.triangle",
                                       description: Text("Part of the app is missing. Build and install it again."))
            } else if model.source == nil {
                WelcomeView(dropping: dropping)
            } else if let plan = model.plan, !plan.days.isEmpty {
                ReviewView(plan: plan)
            } else if model.plan != nil {
                ContentUnavailableView {
                    Label("No videos here", systemImage: "video.slash")
                } description: {
                    Text("\(model.source?.lastPathComponent ?? "This folder") and the folders inside it have no video files.")
                } actions: {
                    Button("Choose Another Folder…", action: model.chooseSource)
                }
            } else {
                ScanningView()
            }
        }
        .toolbar {
            if let uploader = model.uploader {
                ToolbarItem(placement: .primaryAction) { UploadsButton(uploader: uploader) }
            }
        }
        .navigationTitle(model.source?.lastPathComponent ?? "VideoMerger")
        .dropDestination(for: URL.self) { urls, _ in
            guard let url = urls.first, !model.isSaving else { return false }
            model.open(url)
            return true
        } isTargeted: { dropping = $0 }
        .alert("Something needs attention", isPresented: Binding(get: { model.problem != nil }, set: { if !$0 { model.problem = nil } })) {
            Button("OK") {}
        } message: {
            Text(model.problem ?? "")
        }
        .sheet(item: $model.summary) { SummaryView(summary: $0) }
    }
}

struct WelcomeView: View {
    @Environment(AppModel.self) private var model
    let dropping: Bool

    var body: some View {
        VStack(spacing: 28) {
            VStack(spacing: 14) {
                Image(systemName: "sdcard")
                    .font(.system(size: 44, weight: .light))
                    .foregroundStyle(dropping ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                VStack(spacing: 4) {
                    Text("Drop a camera card or folder here").font(.title2.weight(.semibold))
                    Text("Each day of clips becomes one video on your drive. The originals are never changed.")
                        .foregroundStyle(.secondary)
                }
                Button("Choose Folder…", action: model.chooseSource)
                    .controlSize(.large)
                    .keyboardShortcut(.defaultAction)
                    .padding(.top, 4)
            }
            .multilineTextAlignment(.center)
            .padding(36)
            .frame(maxWidth: 520)
            .background {
                RoundedRectangle(cornerRadius: 12)
                    .strokeBorder(dropping ? AnyShapeStyle(.tint) : AnyShapeStyle(.quaternary),
                                  style: StrokeStyle(lineWidth: 1.5, dash: [6, 5]))
            }

            if !model.cards.isEmpty || !recents.isEmpty {
                VStack(alignment: .leading, spacing: 18) {
                    places("Connected", model.cards, icon: "sdcard")
                    places("Recent", recents, icon: "folder")
                }
                .frame(maxWidth: 520, alignment: .leading)
            }

            if let uploader = model.uploader, !uploader.connected {
                ConnectPrompt().padding(.horizontal, 8).frame(maxWidth: 520)
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var recents: [String] { Array(model.recents.filter { !model.cards.contains($0) }.prefix(3)) }

    @ViewBuilder private func places(_ title: String, _ paths: [String], icon: String) -> some View {
        if !paths.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(.secondary).padding(.leading, 8)
                ForEach(paths, id: \.self) { path in
                    PlaceRow(path: path, icon: icon) { model.open(URL(fileURLWithPath: path)) }
                }
            }
        }
    }
}

private struct PlaceRow: View {
    let path: String
    let icon: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack {
                Label(URL(fileURLWithPath: path).lastPathComponent, systemImage: icon)
                Spacer()
                Text((URL(fileURLWithPath: path).deletingLastPathComponent().path as NSString).abbreviatingWithTildeInPath)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .contentShape(Rectangle())
            .background(hovering ? AnyShapeStyle(.quaternary) : AnyShapeStyle(.clear), in: RoundedRectangle(cornerRadius: 6))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

struct ScanningView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(spacing: 14) {
            if let scan = model.scan, scan.total > 0 {
                ProgressView(value: Double(scan.done), total: Double(scan.total)).frame(width: 260)
                Text("Reading clip \(scan.done) of \(scan.total)").monospacedDigit().foregroundStyle(.secondary)
            } else {
                ProgressView().controlSize(.small)
                Text("Looking for videos").foregroundStyle(.secondary)
            }
            Button("Cancel", action: model.close).keyboardShortcut(.cancelAction)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct SummaryView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let summary: Summary

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 14) {
                Image(systemName: summary.unsaved.isEmpty ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                    .font(.system(size: 34))
                    .foregroundStyle(summary.unsaved.isEmpty ? .green : .orange)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.title2.weight(.semibold))
                    Text(subtitle).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(summary.videos) { video in
                        HStack(alignment: .firstTextBaseline) {
                            Image(systemName: video.state == .done ? "checkmark" : video.state == .failed ? "xmark" : "minus")
                                .foregroundStyle(video.state == .failed ? .orange : .secondary)
                                .frame(width: 16)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(video.name)
                                if let message = video.message {
                                    Text(message).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                } else if video.state != .done {
                                    Text("Not saved").font(.callout).foregroundStyle(.secondary)
                                }
                            }
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxHeight: 220)
            .fixedSize(horizontal: false, vertical: summary.videos.count < 8 && summary.unsaved.isEmpty)

            VStack(alignment: .leading, spacing: 6) {
                if summary.photos > 0 {
                    Text("\(Format.count(summary.photos, "photo")) in this folder \(summary.photos == 1 ? "was" : "were") not copied. VideoMerger only saves videos.")
                }
                if summary.uploading > 0 {
                    Text("\(summary.uploading == 1 ? "It is" : "They are") now uploading to YouTube. Leave the app open and the drive plugged in until that finishes. If you can’t, it continues next time.")
                }
                Text("Keep the original clips until these videos are backed up somewhere else too.")
            }
            .font(.callout)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)

            HStack {
                if !summary.saved.isEmpty {
                    Button("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting(summary.saved.compactMap { $0.path.map(URL.init(fileURLWithPath:)) })
                    }
                }
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(24)
        .frame(width: 460)
    }

    private var title: String {
        if summary.unsaved.isEmpty { return "\(Format.count(summary.saved.count, "video")) saved" }
        if summary.stopped == "cancelled" { return "Saving stopped" }
        if summary.stopped == "disconnected" { return "The drive was disconnected" }
        return "\(Format.count(summary.unsaved.count, "video")) not saved"
    }

    private var subtitle: String {
        summary.unsaved.isEmpty
            ? "Every video was read back from \(Format.place(model.archive)) and checked."
            : "\(summary.saved.count) of \(summary.videos.count) saved. The originals are untouched, so you can try again."
    }
}
