import QuickLook
import SwiftUI
import VideoMergerCore

struct ReviewView: View {
    @Environment(AppModel.self) private var model
    let plan: Plan

    var body: some View {
        @Bindable var model = model
        NavigationSplitView {
            List(selection: $model.selected) {
                ForEach(months, id: \.name) { month in
                    Section(month.name) {
                        ForEach(month.days) { DayRow(day: $0).tag($0.date) }
                    }
                }
            }
            .navigationSplitViewColumnWidth(min: 230, ideal: 260, max: 340)
        } detail: {
            Group {
                if let day = plan.day(model.selected) {
                    DayView(day: day).id(day.date)
                } else {
                    ContentUnavailableView("Select a day", systemImage: "calendar")
                }
            }
            .safeAreaInset(edge: .bottom, spacing: 0) { SaveBar(plan: plan) }
        }
        .navigationSubtitle(subtitle)
        .toolbar {
            ToolbarItemGroup {
                Button("Reload Folder", systemImage: "arrow.clockwise", action: model.reload)
                    .help("Look for new clips in this folder")
                Button("Open Folder", systemImage: "folder", action: model.chooseSource)
                    .help("Open a different card or folder")
            }
        }
        .toolbar(removing: .sidebarToggle)
    }

    private var subtitle: String {
        let clips = plan.days.flatMap(\.clips)
        var parts = [Format.count(clips.count, "clip"), Format.count(plan.days.count, "day")]
        if plan.duplicates > 0 { parts.append("\(Format.count(plan.duplicates, "exact copy").replacingOccurrences(of: "copys", with: "copies")) ignored") }
        return parts.joined(separator: ", ")
    }

    private var months: [(name: String, days: [Plan.Day])] {
        plan.days.reduce(into: []) { months, day in
            let name = Format.month(day.date)
            if months.last?.name == name { months[months.count - 1].days.append(day) } else { months.append((name, [day])) }
        }
    }
}

private struct DayRow: View {
    @Environment(AppModel.self) private var model
    let day: Plan.Day

    var body: some View {
        HStack(spacing: 10) {
            if day.status == .ready {
                Toggle("Save \(Format.shortDay(day.date))", isOn: Binding(get: { model.isChecked(day) }, set: { model.setChecked(day, $0) }))
                    .labelsHidden()
                    .frame(width: 16)
                    .disabled(model.isSaving)
            } else {
                Image(systemName: icon).foregroundStyle(day.status == .held ? .orange : .secondary).frame(width: 16)
            }
            if let first = day.clips.first(where: { $0.problem == nil }) ?? day.clips.first {
                Thumbnail(clip: first, fill: true)
                    .frame(width: 52, height: 34)
                    .clipShape(RoundedRectangle(cornerRadius: 4))
            }
            VStack(alignment: .leading, spacing: 1) {
                Text(Format.shortDay(day.date)).lineLimit(1)
                Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(1)
            }
        }
        .padding(.vertical, 3)
        .accessibilityElement(children: .combine)
    }

    private var icon: String {
        switch day.status {
        case .held: "questionmark.circle"
        case .saved: "checkmark"
        default: "minus"
        }
    }

    private var detail: String {
        switch day.status {
        case .ready: "\(Format.count(day.clips(.new).count, "clip")), \(Format.size(day.clips(.new).totalSize))"
        case .held: "Date already on drive"
        case .saved: "Saved"
        case .empty: "Nothing to save"
        }
    }
}

private struct DayView: View {
    @Environment(AppModel.self) private var model
    let day: Plan.Day
    @State private var preview: URL?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(Format.longDay(day.date)).font(.largeTitle.weight(.semibold))
                    Text([Format.count(day.counted.count, "clip"), Format.length(day.counted.totalDuration), Format.size(day.counted.totalSize)]
                        .joined(separator: "  ·  "))
                        .foregroundStyle(.secondary)
                }
                notes
                ForEach(day.videos) { video in
                    clipSection(day.clips(in: video)) { VideoHeader(video: video, clips: day.clips(in: video), held: day.status == .held) }
                }
                extra("Already saved", day.clips(.saved))
                extra("Left out", day.clips(.excluded))
                extra("Can’t be read", day.clips(.broken))
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .quickLookPreview($preview, in: day.clips.map(\.url))
    }

    @ViewBuilder private var notes: some View {
        if let uploader = model.uploader, uploader.connected, !day.clips(.saved).isEmpty, !model.isSaving {
            SavedDayUploads(uploader: uploader, day: day)
        }
        if day.status == .held {
            VStack(alignment: .leading, spacing: 10) {
                Text("The drive already has \(existing) from this day. These clips may be in it already, so they won’t be saved unless you say so.")
                HStack {
                    Button("Save as a Second Video") { model.setBeside(day, true) }
                    if let first = day.existing.first {
                        Button("Show Existing in Finder") {
                            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: model.archive).appending(path: first)])
                        }
                    }
                }
                .disabled(model.isSaving)
            }
            .fixedSize(horizontal: false, vertical: true)
        } else if model.choices.beside.contains(day.date), !day.existing.isEmpty, day.status == .ready {
            HStack {
                Text("This will be saved next to \(existing), which stays as it is.").foregroundStyle(.secondary)
                Button("Undo") { model.setBeside(day, false) }.buttonStyle(.link).disabled(model.isSaving)
            }
        }
        if day.mixed, day.status == .ready {
            VStack(alignment: .leading, spacing: 4) {
                Toggle("Combine this day into one video", isOn: Binding(get: { day.combined }, set: { model.setCombined(day, $0) }))
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .disabled(model.isSaving)
                Text(day.combined
                     ? "The clips are re-encoded to match. This takes longer and loses a little quality, and clips with a different shape get black bars."
                     : "The camera recorded this day in more than one format, so each format gets its own video at full quality.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var existing: String {
        let names = day.existing.map { URL(fileURLWithPath: $0).lastPathComponent }
        return names.count <= 2 ? names.joined(separator: " and ") : "\(names.count) videos"
    }

    @ViewBuilder private func extra(_ title: String, _ clips: [Plan.Clip]) -> some View {
        if !clips.isEmpty { clipSection(clips) { Text(title).font(.headline) } }
    }

    private func clipSection(_ clips: [Plan.Clip], @ViewBuilder header: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            header()
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150, maximum: 220), spacing: 14)], alignment: .leading, spacing: 16) {
                ForEach(clips) { clip in ClipTile(clip: clip) { preview = clip.url } }
            }
        }
    }
}

private struct VideoHeader: View {
    @Environment(AppModel.self) private var model
    let video: Plan.Video
    let clips: [Plan.Clip]
    let held: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(video.name).font(.headline).textSelection(.enabled)
                Text(detail).foregroundStyle(.secondary)
                Spacer()
                status
            }
            if let progress, progress.state == .working {
                ProgressView(value: progress.progress).accessibilityLabel(video.name)
            }
        }
        .opacity(held ? 0.6 : 1)
    }

    private var progress: VideoProgress? { model.saving?.first { $0.name == video.name } }

    private var detail: String {
        video.encode ? "\(Format.count(clips.count, "clip")), re-encoded" : clips.first?.format ?? ""
    }

    @ViewBuilder private var status: some View {
        switch progress?.state {
        case .waiting: Text("Waiting").foregroundStyle(.secondary)
        case .working: Text(progress?.step ?? "").foregroundStyle(.secondary)
        case .done: Label("Saved", systemImage: "checkmark").foregroundStyle(.secondary)
        case .failed: Label("Not saved", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
        case nil: EmptyView()
        }
    }
}

private struct ClipTile: View {
    @Environment(AppModel.self) private var model
    let clip: Plan.Clip
    let open: () -> Void
    @State private var hovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Button(action: open) {
                Thumbnail(clip: clip)
                    .aspectRatio(16 / 9, contentMode: .fit)
                    .overlay {
                        if hovering, clip.problem == nil {
                            Image(systemName: "play.circle.fill")
                                .font(.system(size: 34))
                                .symbolRenderingMode(.palette)
                                .foregroundStyle(.white, .black.opacity(0.55))
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Preview \(clip.name)")
            .onHover { hovering = $0 }
            HStack {
                Text(Date(timeIntervalSince1970: clip.time).formatted(date: .omitted, time: .shortened))
                Spacer()
                Text(Format.length(clip.duration)).foregroundStyle(.secondary).monospacedDigit()
            }
            .font(.callout)
            if let note {
                Text(note).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        .opacity(clip.state == .excluded ? 0.5 : 1)
        .help(clip.name)
        .contextMenu {
            Button("Preview", action: open)
            Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([clip.url]) }
            Divider()
            if clip.state == .excluded {
                Button("Include This Clip") { model.setLeftOut(clip, false) }
            } else if clip.state == .new {
                Button("Leave Out This Clip") { model.setLeftOut(clip, true) }
            }
        }
    }

    private var note: String? {
        if let problem = clip.problem { return problem }
        if let file = clip.file { return "In \(URL(fileURLWithPath: file).lastPathComponent)" }
        return clip.dateUncertain ? "The camera didn’t record a local date" : nil
    }
}

struct SaveBar: View {
    @Environment(AppModel.self) private var model
    let plan: Plan

    var body: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 16) {
                if let saving = model.saving { progress(saving) } else { ready }
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 12)
            .frame(minHeight: 60)
        }
        .background(.bar)
    }

    @ViewBuilder private var ready: some View {
        Image(systemName: plan.archiveProblem == nil ? "externaldrive" : "externaldrive.badge.exclamationmark")
            .font(.title2)
            .foregroundStyle(plan.archiveProblem == nil ? AnyShapeStyle(.secondary) : AnyShapeStyle(.orange))
        VStack(alignment: .leading, spacing: 1) {
            HStack(spacing: 6) {
                Text(Format.place(plan.archive)).fontWeight(.medium).lineLimit(1)
                Button("Change…", action: model.chooseArchive).buttonStyle(.link)
            }
            Text(status).font(.callout).foregroundStyle(tight ? .orange : .secondary).lineLimit(2)
        }
        .help(plan.archive)
        Spacer()
        if model.uploader?.connected == true {
            Toggle("Upload to YouTube, \(model.privacy.rawValue)", isOn: Bindable(model).uploadAfterSaving)
                .help("Also send each saved video to YouTube as \(model.privacy.rawValue)")
        }
        if readOnly, let app = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.joekhosbayar.ntfswriter") {
            Button("Open NTFS Writer") { NSWorkspace.shared.open(app) }.controlSize(.large)
        }
        Button(days.isEmpty ? "Save" : "Save \(Format.count(days.count, "Day"))", action: model.save)
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(!model.canSave)
    }

    private var days: [Plan.Day] { model.checkedDays }
    private var needed: Int64 { days.flatMap { $0.clips(.new) }.totalSize }
    private var tight: Bool { plan.free.map { $0 < needed } ?? false }
    private var readOnly: Bool { plan.archiveProblem?.contains("read-only") ?? false }

    private var status: String {
        if readOnly { return "Connected, but this Mac can’t write to it yet" }
        if plan.archiveProblem != nil {
            return plan.archive.hasPrefix("/Volumes/") ? "Not connected. Plug in the drive to save." : "This folder is missing"
        }
        let free = plan.free.map { "\(Format.size($0)) free" } ?? ""
        return days.isEmpty ? free : "\(Format.size(needed)) to save, \(free)"
    }

    @ViewBuilder private func progress(_ saving: [VideoProgress]) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            ProgressView(value: saving.overall).accessibilityLabel("Overall progress")
            HStack {
                Text(model.stopping ? "Stopping" : current(saving)).lineLimit(1)
                Spacer()
                TimelineView(.periodic(from: .now, by: 5)) { context in
                    Text(remaining(saving, at: context.date)).monospacedDigit()
                }
            }
            .font(.callout)
            .foregroundStyle(.secondary)
        }
        Button("Stop", action: model.stop).controlSize(.large).disabled(model.stopping)
    }

    private func current(_ saving: [VideoProgress]) -> String {
        guard let index = saving.firstIndex(where: { $0.state == .working }) else { return "Getting ready" }
        return "Video \(index + 1) of \(saving.count): \(saving[index].name), \(saving[index].step.lowercased())"
    }

    private func remaining(_ saving: [VideoProgress], at now: Date) -> String {
        guard let start = model.startedSaving, !model.stopping else { return "" }
        let elapsed = now.timeIntervalSince(start), share = saving.overall
        guard elapsed > 8, share > 0.03 else { return "" }
        return Format.remaining(elapsed / share * (1 - share))
    }
}
