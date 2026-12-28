import AppKit
import AuthenticationServices
import Observation
import VideoMergerCore

/// What happened in the last save, kept until the summary is dismissed.
struct Summary: Identifiable {
    let id = UUID()
    var videos: [VideoProgress]
    var stopped: String?
    var photos: Int
    /// How many of the saved videos are now on their way to YouTube.
    var uploading = 0
    var saved: [VideoProgress] { videos.filter { $0.state == .done } }
    var unsaved: [VideoProgress] { videos.filter { $0.state != .done } }
}

@MainActor @Observable
final class AppModel {
    static let defaultArchive = "/Volumes/My Passport/Photos and Videos/Digital Cameras/Videos"

    private(set) var source: URL?
    private(set) var plan: Plan?
    private(set) var scan: (done: Int, total: Int)?
    private(set) var cards: [String] = []
    private(set) var recents: [String]
    /// Present while saving, one entry per video.
    private(set) var saving: [VideoProgress]?
    private(set) var startedSaving: Date?
    private(set) var stopping = false
    private(set) var engineMissing = false
    private(set) var choices: Choices
    var summary: Summary?
    var problem: String?
    var selected: String?
    private var unchecked: Set<String> = []

    let thumbnails = Thumbnails()
    /// Missing when the app was built without a Google client ID.
    let uploader: Uploader?
    private(set) var connecting = false
    var showingUploads = false
    private let clientID: String?
    private var signIn: SignInWindow?
    private var uploadAwake: NSObjectProtocol?
    private var uploadThisSave = false
    private var engine: EngineClient?
    private var watcher: VolumeWatcher?
    private var awake: NSObjectProtocol?
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let google = GoogleSetup.current
        clientID = google?.clientID
        uploader = google.map { Uploader(youtube: YouTube(clientID: $0.clientID, tokens: $0.tokens, servers: $0.servers), file: $0.record) }
        recents = defaults.stringArray(forKey: "recents") ?? []
        var choices = Choices(archive: defaults.string(forKey: "archive") ?? Self.defaultArchive)
        choices.fast = defaults.object(forKey: "fast") as? Bool ?? true
        self.choices = choices
        uploadAfterSaving = defaults.object(forKey: "upload") as? Bool ?? true
        privacy = Privacy(rawValue: defaults.string(forKey: "privacy") ?? "") ?? .private
        startEngine()
        watcher = VolumeWatcher { [weak self] in self?.volumesChanged() }
        uploader?.onActive = { [weak self] active in self?.keepAwakeForUploads(active) }
        uploader?.kick()
    }

    // MARK: Engine

    private func startEngine() {
        guard let location = EngineClient.Location.find() else {
            engineMissing = true
            return
        }
        do {
            engine = try EngineClient(at: location, onEvent: { [weak self] event in
                MainActor.assumeIsolated { self?.handle(event) }
            }, onExit: { [weak self] in
                MainActor.assumeIsolated { self?.engineStopped() }
            })
            engine?.send(.cards(archive: choices.archive))
        } catch {
            engineMissing = true
        }
    }

    private func engineStopped() {
        guard engine != nil else { return }
        engine = nil
        let wasSaving = saving != nil
        endSaving()
        scan = nil
        problem = wasSaving
            ? "Saving stopped unexpectedly. Your original clips are untouched. Save again to continue where it left off."
            : "VideoMerger had to restart its video engine."
        startEngine()
        if let source { open(source) }
    }

    private func handle(_ event: Event) {
        switch event {
        case .ready(let ffmpeg):
            thumbnails.ffmpeg = URL(fileURLWithPath: ffmpeg)
        case .cards(let found):
            cards = found
        case .scanning(let done, let total):
            if source != nil { scan = (done, total) }
        case .plan(let new):
            // Late answers for a folder that was already closed.
            guard let source, source.path == new.source else { return }
            scan = nil
            plan = new
            if new.day(selected) == nil {
                selected = (new.days.first { $0.status == .ready || $0.status == .held } ?? new.days.first)?.date
            }
        case .saving(let videos):
            saving = videos
            startedSaving = .now
        case .video(let update):
            saving?.apply(update)
            if update.state == .done, uploadThisSave, let path = update.path { uploader?.add(path, privacy: privacy) }
        case .finished(_, _, let stopped):
            var result = Summary(videos: saving ?? [], stopped: stopped, photos: plan?.photos ?? 0)
            if uploadThisSave { result.uploading = result.saved.count }
            summary = result
            endSaving()
            if !NSApp.isActive { NSApp.requestUserAttention(.informationalRequest) }
        case .cancelled(let during):
            if during == "scan" { close() }
        case .problem(let during, let message):
            problem = message
            if during == "scan" { close() }
            if during == "save" { endSaving() }
        }
    }

    // MARK: Folder

    var isSaving: Bool { saving != nil }
    var isScanning: Bool { source != nil && plan == nil }

    func chooseSource() {
        guard !isSaving, let url = pickFolder("Choose the camera card or folder with your videos.", button: "Open") else { return }
        open(url)
    }

    func open(_ url: URL) {
        guard !isSaving else { return }
        var folder = url.standardizedFileURL
        var isFolder: ObjCBool = false
        FileManager.default.fileExists(atPath: folder.path, isDirectory: &isFolder)
        if !isFolder.boolValue { folder.deleteLastPathComponent() }
        if folder != source {
            choices.excluded = []
            choices.combine = []
            choices.beside = []
            unchecked = []
            selected = nil
        }
        if isScanning { engine?.send(.cancel) }
        source = folder
        plan = nil
        scan = (0, 0)
        recents = Array(([folder.path] + recents.filter { $0 != folder.path }).prefix(5))
        defaults.set(recents, forKey: "recents")
        engine?.send(.scan(source: folder.path, choices))
    }

    func reload() {
        if let source, !isSaving { open(source) }
    }

    func close() {
        guard !isSaving else { return }
        if isScanning { engine?.send(.cancel) }
        source = nil
        plan = nil
        scan = nil
        selected = nil
        engine?.send(.cards(archive: choices.archive))
    }

    func forgetRecents() {
        recents = []
        defaults.removeObject(forKey: "recents")
    }

    // MARK: Choices

    func isChecked(_ day: Plan.Day) -> Bool { day.status == .ready && !unchecked.contains(day.date) }

    func setChecked(_ day: Plan.Day, _ on: Bool) {
        if on { unchecked.remove(day.date) } else { unchecked.insert(day.date) }
    }

    var checkedDays: [Plan.Day] { plan?.days.filter(isChecked) ?? [] }

    func setCombined(_ day: Plan.Day, _ on: Bool) {
        if on { choices.combine.insert(day.date) } else { choices.combine.remove(day.date) }
        replan()
    }

    func setBeside(_ day: Plan.Day, _ on: Bool) {
        if on { choices.beside.insert(day.date) } else { choices.beside.remove(day.date) }
        unchecked.remove(day.date)
        replan()
    }

    func setLeftOut(_ clip: Plan.Clip, _ out: Bool) {
        if out { choices.excluded.insert(clip.id) } else { choices.excluded.remove(clip.id) }
        replan()
    }

    var archive: String {
        get { choices.archive }
        set {
            choices.archive = newValue
            defaults.set(newValue, forKey: "archive")
            replan()
        }
    }

    var fast: Bool {
        get { choices.fast }
        set {
            choices.fast = newValue
            defaults.set(newValue, forKey: "fast")
        }
    }

    func chooseArchive() {
        if let url = pickFolder("Choose where the finished videos go. Each year gets its own folder inside it.", button: "Choose") {
            archive = url.path
        }
    }

    private func replan() {
        guard plan != nil, !isSaving else { return }
        engine?.send(.plan(choices))
    }

    private func volumesChanged() {
        uploader?.kick()
        if source == nil { engine?.send(.cards(archive: choices.archive)) }
        replan()
    }

    // MARK: Saving

    var canSave: Bool { !isSaving && !checkedDays.isEmpty && plan?.archiveProblem == nil }

    func save() {
        guard canSave else { return }
        saving = []
        stopping = false
        uploadThisSave = willUpload
        awake = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleSystemSleepDisabled],
                                                      reason: "Saving videos to the drive")
        engine?.send(.save(dates: checkedDays.map(\.date), choices))
    }

    func stop() {
        stopping = true
        engine?.send(.cancel)
    }

    private func endSaving() {
        saving = nil
        startedSaving = nil
        stopping = false
        if let awake { ProcessInfo.processInfo.endActivity(awake) }
        awake = nil
    }

    func shutDown() {
        let running = engine
        engine = nil
        running?.close()
        running?.waitForExit(seconds: 5)
    }

    // MARK: YouTube

    /// Send each saved video to YouTube too.
    var uploadAfterSaving = true { didSet { defaults.set(uploadAfterSaving, forKey: "upload") } }
    var privacy = Privacy.private { didSet { defaults.set(privacy.rawValue, forKey: "privacy") } }
    var willUpload: Bool { uploadAfterSaving && uploader?.connected == true }
    var isUploading: Bool { uploader?.active == true }

    func connectYouTube() {
        guard let clientID, let uploader, !connecting else { return }
        connecting = true
        let request = SignInRequest(clientID: clientID)
        signIn = SignInWindow(request) { [weak self] result in
            guard let self else { return }
            signIn = nil
            Task {
                do {
                    if let callback = try result.get() { try await uploader.finishSignIn(request, callback: callback) }
                } catch YouTubeError.refused(let message) {
                    self.problem = message
                } catch {
                    self.problem = "YouTube could not be reached. Check the internet connection and try again."
                }
                self.connecting = false
                NSApp.activate()
            }
        }
    }

    func disconnectYouTube() {
        guard let uploader else { return }
        if uploader.active {
            let alert = NSAlert()
            alert.messageText = "Disconnect while videos are waiting to upload?"
            alert.informativeText = "\(Format.count(uploader.pending.count, "video")) won’t be uploaded. Videos on your drive and already on YouTube stay where they are."
            alert.addButton(withTitle: "Stay Connected")
            alert.addButton(withTitle: "Disconnect")
            guard alert.runModal() == .alertSecondButtonReturn else { return }
        }
        Task { await uploader.disconnect() }
    }

    /// Videos on the drive that this day's saved clips are in.
    func savedVideos(_ day: Plan.Day) -> [String] {
        let names = Set(day.clips.compactMap(\.file))
        return names.sorted().map { URL(fileURLWithPath: archive).appending(path: $0).path }
    }

    private func keepAwakeForUploads(_ active: Bool) {
        if active, uploadAwake == nil {
            uploadAwake = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleSystemSleepDisabled], reason: "Uploading videos to YouTube")
        } else if !active, let token = uploadAwake {
            ProcessInfo.processInfo.endActivity(token)
            uploadAwake = nil
        }
    }

    private func pickFolder(_ message: String, button: String) -> URL? {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.message = message
        panel.prompt = button
        return panel.runModal() == .OK ? panel.url : nil
    }
}

/// Tells the app when cards and drives come and go.
final class VolumeWatcher {
    private var observers: [NSObjectProtocol] = []

    init(onChange: @escaping @MainActor () -> Void) {
        for name in [NSWorkspace.didMountNotification, NSWorkspace.didUnmountNotification, NSWorkspace.didRenameVolumeNotification] {
            observers.append(NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main) { _ in
                MainActor.assumeIsolated { onChange() }
            })
        }
    }

    deinit { observers.forEach { NSWorkspace.shared.notificationCenter.removeObserver($0) } }
}
