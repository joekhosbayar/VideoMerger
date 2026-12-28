import Foundation
import Observation

public struct Upload: Codable, Equatable, Identifiable, Sendable {
    /// held: the channel already has a video from this date, so the person decides.
    public enum State: String, Codable, Sendable { case waiting, held, done, failed }

    public var id = UUID()
    public var path: String
    public var title: String
    public var privacy: Privacy
    public var size: Int64
    public var modified: Double
    public var state: State = .waiting
    public var sent: Int64 = 0
    public var message: String?
    public var videoID: String?
    /// YouTube has finished processing the video.
    public var processed = false
    var session: URL?
    /// The person already said yes to a second video from this date.
    var allowDuplicate = false

    public var link: URL? { videoID.flatMap { URL(string: "https://studio.youtube.com/video/\($0)/edit") } }
    public var progress: Double { state == .done ? 1 : size > 0 ? Double(sent) / Double(size) : 0 }

    /// "2026-05-13_02.mp4" becomes "2026 05 13 (2)", matching the titles already on the channel.
    public static func title(for path: String) -> String {
        let name = URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
        guard let match = name.wholeMatch(of: #/(\d{4})-(\d\d)-(\d\d)(?:_(\d+))?/#) else { return name }
        let date = "\(match.1) \(match.2) \(match.3)"
        return match.4.flatMap { Int($0) }.map { "\(date) (\($0))" } ?? date
    }
}

/// Uploads finished videos one at a time and remembers where it got to, so quitting, sleeping,
/// losing the internet, or unplugging the drive only pauses it.
@MainActor @Observable
public final class Uploader {
    /// Why nothing is moving right now.
    public enum Pause: Equatable { case drive(String), internet, limit, signIn }

    public private(set) var uploads: [Upload] = []
    public private(set) var channel: Channel?
    public private(set) var current: UUID?
    public private(set) var pause: Pause?
    /// Called when uploading starts or stops, to keep the Mac awake.
    @ObservationIgnored public var onActive: ((Bool) -> Void)?

    @ObservationIgnored private let youtube: YouTube
    @ObservationIgnored private let file: URL
    @ObservationIgnored private let chunk: Int
    @ObservationIgnored private let patience: Double
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var nap: Task<Void, Never>?

    private struct Saved: Codable {
        var channel: Channel?
        var uploads: [Upload]
    }

    /// patience scales the waits between retries; tests make them short.
    public init(youtube: YouTube, file: URL, chunk: Int = 32 << 20, patience: Double = 1) {
        self.youtube = youtube
        self.file = file
        self.chunk = chunk
        self.patience = patience
        if let data = try? Data(contentsOf: file) {
            if let saved = try? JSONDecoder().decode(Saved.self, from: data) {
                uploads = saved.uploads
                channel = saved.channel
            } else {
                // Never overwrite a record that can't be read.
                try? FileManager.default.moveItem(at: file, to: file.appendingPathExtension("damaged-\(Int(Date.now.timeIntervalSince1970))"))
            }
        }
    }

    public var connected: Bool { channel != nil }
    public var pending: [Upload] { uploads.filter { $0.state == .waiting } }
    public var needsAttention: [Upload] { uploads.filter { $0.state == .held || $0.state == .failed } }
    public var active: Bool { connected && !pending.isEmpty }

    /// 0 to 1 across the unfinished uploads.
    public var progress: Double {
        let total = pending.reduce(0) { $0 + $1.size }
        return total > 0 ? Double(pending.reduce(0) { $0 + $1.sent }) / Double(total) : 0
    }

    // MARK: Account

    public func finishSignIn(_ request: SignInRequest, callback: URL) async throws {
        try await youtube.finishSignIn(request, callback: callback)
        let found = try await youtube.channel()
        if found.id != channel?.id {
            for index in uploads.indices { uploads[index].session = nil }
            for index in uploads.indices where uploads[index].state == .waiting { uploads[index].sent = 0 }
        }
        channel = found
        pause = nil
        save()
        kick()
    }

    /// Signs out and forgets unfinished uploads. Videos on the drive and on YouTube stay.
    public func disconnect() async {
        task?.cancel()
        await task?.value
        channel = nil
        pause = nil
        uploads.removeAll { $0.state != .done }
        save()
        await youtube.signOut()
    }

    // MARK: Queue

    /// The upload for exactly this file, if it was ever queued.
    public func upload(for path: String) -> Upload? {
        guard let match = uploads.last(where: { $0.path == path }) else { return nil }
        guard let now = Self.stat(path) else { return match }
        return now.size == match.size && abs(now.modified - match.modified) < 2 ? match : nil
    }

    public func add(_ path: String, privacy: Privacy) {
        guard connected, let now = Self.stat(path) else { return }
        if let existing = upload(for: path) {
            if existing.state == .failed { retry(existing.id) }
            return
        }
        uploads.append(Upload(path: path, title: Upload.title(for: path), privacy: privacy, size: now.size, modified: now.modified))
        save()
        kick()
    }

    public func retry(_ id: UUID) {
        change(id) {
            if $0.state == .held { $0.allowDuplicate = true }
            $0.state = .waiting
            $0.message = nil
            $0.videoID = nil
            $0.processed = false
            $0.session = nil
            $0.sent = 0
        }
        kick()
    }

    /// Takes an upload off the list. It never deletes a video.
    public func remove(_ id: UUID) {
        let wasCurrent = current == id
        uploads.removeAll { $0.id == id }
        save()
        if wasCurrent { restart() }
    }

    public func clearFinished() {
        uploads.removeAll { $0.state == .done }
        save()
    }

    /// Something changed (a drive appeared, the app opened): try again now.
    public func kick() {
        nap?.cancel()
        guard task == nil, connected else { return }
        task = Task { [weak self] in
            await self?.run()
            guard let self else { return }
            self.task = nil
            self.current = nil
            self.onActive?(false)
        }
    }

    /// Stops for now. Unfinished uploads stay on the list.
    public func stop() async {
        task?.cancel()
        await task?.value
    }

    private func restart() {
        let old = task
        old?.cancel()
        Task {
            await old?.value
            kick()
        }
    }

    // MARK: Working through the queue

    private func run() async {
        var failures = 0
        while !Task.isCancelled {
            guard let next = uploads.first(where: { $0.state == .waiting && Self.stat($0.path) != nil }) else {
                current = nil
                onActive?(false)
                pause = pending.first.map { .drive(Format.place($0.path)) }
                guard uploads.contains(where: { $0.state == .done && !$0.processed }) else { return }
                await checkProcessing()
                if uploads.contains(where: { $0.state == .done && !$0.processed }) { await rest(120) }
                continue
            }
            current = next.id
            onActive?(true)
            let before = next.sent
            do {
                try await send(next)
                failures = 0
                pause = nil
            } catch YouTubeError.signedOut {
                pause = .signIn
                return
            } catch YouTubeError.limit {
                pause = .limit
                onActive?(false)
                await rest(3600)
            } catch YouTubeError.unreachable {
                if let now = uploads.first(where: { $0.id == next.id }), now.sent > before { failures = 0 }
                pause = .internet
                await rest(min(300, 5 * pow(2, Double(failures))))
                failures += 1
            } catch YouTubeError.sessionLost {
                change(next.id) { $0.session = nil; $0.sent = 0 }
                failures += 1
                if failures > 5 { change(next.id) { $0.state = .failed; $0.message = "YouTube kept dropping this upload." }; failures = 0 }
            } catch YouTubeError.fileUnavailable {
                // Gone, or still settling after the drive was plugged back in.
                await rest(5)
            } catch YouTubeError.refused(let message) {
                change(next.id) { $0.state = .failed; $0.message = message; $0.session = nil }
            } catch {
                return // cancelled
            }
        }
    }

    private func send(_ item: Upload) async throws {
        guard let now = Self.stat(item.path) else { throw YouTubeError.fileUnavailable }
        var session = item.session
        if now.size != item.size || abs(now.modified - item.modified) >= 2 {
            change(item.id) { $0.size = now.size; $0.modified = now.modified; $0.session = nil; $0.sent = 0 }
            session = nil
        }
        let size = now.size

        var step = YouTube.Step.partial(next: 0)
        if let session { step = try await youtube.resumeUpload(session, size: size) }
        if session == nil {
            if !item.allowDuplicate, let channel {
                let mine = Set(uploads.compactMap(\.videoID))
                let date = String(item.title.prefix(10))
                if let match = try await youtube.titles(in: channel).first(where: { !mine.contains($0.key) && $0.value.hasPrefix(date) }) {
                    change(item.id) { $0.state = .held; $0.message = "YouTube already has “\(match.value)”." }
                    return
                }
            }
            session = try await youtube.startUpload(title: item.title, privacy: item.privacy, size: size)
            change(item.id) { $0.session = session }
        }
        guard let session else { return }

        guard let handle = FileHandle(forReadingAtPath: item.path) else { throw YouTubeError.fileUnavailable }
        defer { try? handle.close() }
        while case .partial(let offset) = step {
            try Task.checkCancellation()
            change(item.id) { $0.sent = offset }
            pause = nil
            let count = Int(min(Int64(chunk), size - offset))
            guard count > 0 else { throw YouTubeError.sessionLost }
            let data = try await Task.detached { () -> Data in
                guard (try? handle.seek(toOffset: UInt64(offset))) != nil, let data = try? handle.read(upToCount: count), data.count == count
                else { throw YouTubeError.fileUnavailable }
                return data
            }.value
            step = try await youtube.sendChunk(session, data, at: offset, size: size) { [weak self] sent in
                Task { @MainActor in self?.moved(item.id, to: offset + sent) }
            }
            if case .partial(let next) = step, next <= offset { throw YouTubeError.unreachable }
        }
        if case .complete(let id, let privacy) = step {
            change(item.id) {
                $0.state = .done
                $0.videoID = id
                $0.sent = size
                $0.session = nil
                $0.message = privacy == item.privacy.rawValue ? nil : "YouTube made this video \(privacy), not \(item.privacy.rawValue)."
            }
        }
    }

    private func checkProcessing() async {
        for item in uploads where item.state == .done && !item.processed {
            guard let id = item.videoID, let status = try? await youtube.status(of: id), status.finished else { continue }
            change(item.id) {
                $0.processed = true
                if let problem = status.problem { $0.state = .failed; $0.message = problem }
            }
        }
    }

    /// Waits, unless kick() says something changed.
    private func rest(_ seconds: Double) async {
        let nap = Task { _ = try? await Task.sleep(for: .seconds(seconds * patience)) }
        self.nap = nap
        await withTaskCancellationHandler { await nap.value } onCancel: { nap.cancel() }
    }

    // MARK: Keeping track

    private func moved(_ id: UUID, to sent: Int64) {
        guard let index = uploads.firstIndex(where: { $0.id == id }), uploads[index].state == .waiting,
              uploads[index].sent < sent else { return }
        uploads[index].sent = sent
    }

    private func change(_ id: UUID, _ edit: (inout Upload) -> Void) {
        guard let index = uploads.firstIndex(where: { $0.id == id }) else { return }
        edit(&uploads[index])
        save()
    }

    private func save() {
        let folder = file.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        guard let data = try? JSONEncoder().encode(Saved(channel: channel, uploads: uploads)) else { return }
        try? data.write(to: file, options: .atomic)
        // Upload addresses work like passwords.
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
    }

    private static func stat(_ path: String) -> (size: Int64, modified: Double)? {
        guard let info = try? FileManager.default.attributesOfItem(atPath: path), let size = info[.size] as? Int64,
              let modified = info[.modificationDate] as? Date else { return nil }
        return (size, modified.timeIntervalSince1970)
    }
}
