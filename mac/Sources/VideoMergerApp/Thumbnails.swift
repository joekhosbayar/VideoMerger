import AppKit
import SwiftUI
import VideoMergerCore

/// One frame per clip, made by the bundled ffmpeg so camcorder files work too.
@MainActor
final class Thumbnails {
    var ffmpeg: URL?
    private let cache = NSCache<NSString, NSImage>()
    private let gate = Gate(limit: 3)

    func cached(_ clip: Plan.Clip) -> NSImage? { cache.object(forKey: key(clip)) }

    func image(for clip: Plan.Clip) async -> NSImage? {
        if let image = cached(clip) { return image }
        guard let ffmpeg, clip.duration > 0 else { return nil }
        await gate.enter()
        defer { Task { await gate.leave() } }
        if Task.isCancelled { return nil }
        let seconds = min(1, clip.duration / 3)
        guard let data = await Self.frame(ffmpeg, clip.path, seconds), let image = NSImage(data: data) else { return nil }
        cache.setObject(image, forKey: key(clip))
        return image
    }

    private func key(_ clip: Plan.Clip) -> NSString { "\(clip.path)|\(clip.size)|\(clip.time)" as NSString }

    private nonisolated static func frame(_ ffmpeg: URL, _ path: String, _ seconds: Double) async -> Data? {
        await withCheckedContinuation { done in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process(), output = Pipe()
                process.executableURL = ffmpeg
                process.arguments = ["-v", "error", "-ss", String(seconds), "-i", path, "-map", "0:v:0", "-frames:v", "1",
                                     "-vf", "scale=480:480:force_original_aspect_ratio=decrease:force_divisible_by=2",
                                     "-pix_fmt", "yuvj420p", "-strict", "unofficial", "-f", "mjpeg", "-"]
                process.standardInput = FileHandle.nullDevice
                process.standardError = FileHandle.nullDevice
                process.standardOutput = output
                guard (try? process.run()) != nil else { return done.resume(returning: nil) }
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                done.resume(returning: data.isEmpty ? nil : data)
            }
        }
    }
}

private actor Gate {
    private var free: Int
    private var waiting: [CheckedContinuation<Void, Never>] = []
    init(limit: Int) { free = limit }

    func enter() async {
        if free > 0 { free -= 1 } else { await withCheckedContinuation { waiting.append($0) } }
    }

    func leave() {
        if waiting.isEmpty { free += 1 } else { waiting.removeFirst().resume() }
    }
}

struct Thumbnail: View {
    @Environment(AppModel.self) private var model
    let clip: Plan.Clip
    /// Fill crops to the frame; otherwise the whole picture shows, so portrait clips look portrait.
    var fill = false
    @State private var image: NSImage?

    var body: some View {
        ZStack {
            Rectangle().fill(.quaternary)
            if let image = image ?? model.thumbnails.cached(clip) {
                if fill {
                    Color.clear.overlay { Image(nsImage: image).resizable().scaledToFill() }.clipped()
                } else {
                    Image(nsImage: image).resizable().scaledToFit()
                }
            } else if clip.problem != nil {
                Image(systemName: "exclamationmark.triangle").foregroundStyle(.secondary)
            }
        }
        .task(id: clip.id) { image = await model.thumbnails.image(for: clip) }
        .accessibilityHidden(true)
    }
}
