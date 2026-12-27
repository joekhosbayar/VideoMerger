import Foundation

/// The choices sent with every request, so the engine keeps no settings of its own.
public struct Choices: Equatable, Sendable {
    public var archive: String
    public var excluded: Set<String> = []
    public var combine: Set<String> = []
    public var beside: Set<String> = []
    public var fast = true

    public init(archive: String) { self.archive = archive }

    var json: [String: Any] {
        ["archive": archive, "excluded": excluded.sorted(), "combine": combine.sorted(),
         "beside": beside.sorted(), "fast": fast]
    }
}

public enum Command: Equatable, Sendable {
    case cards(archive: String)
    case scan(source: String, Choices)
    case plan(Choices)
    case save(dates: [String], Choices)
    case cancel

    public func line() -> Data {
        var body: [String: Any]
        switch self {
        case .cards(let archive): body = ["cmd": "cards", "archive": archive]
        case .scan(let source, let choices):
            body = choices.json
            body["cmd"] = "scan"
            body["source"] = source
        case .plan(let choices):
            body = choices.json
            body["cmd"] = "plan"
        case .save(let dates, let choices):
            body = choices.json
            body["cmd"] = "save"
            body["dates"] = dates
        case .cancel: body = ["cmd": "cancel"]
        }
        var data = (try? JSONSerialization.data(withJSONObject: body, options: .sortedKeys)) ?? Data()
        data.append(0x0A)
        return data
    }
}

public struct VideoProgress: Equatable, Identifiable, Sendable {
    public enum State: String, Decodable, Sendable { case waiting, working, done, failed }
    public var name: String
    public var size: Int64
    public var state: State = .waiting
    public var progress: Double = 0
    public var step = ""
    public var message: String?
    public var path: String?
    public var id: String { name }

    public init(name: String, size: Int64) {
        self.name = name
        self.size = size
    }
}

public enum Event: Equatable, Sendable {
    public struct Update: Decodable, Equatable, Sendable {
        public var name: String
        public var state: VideoProgress.State
        public var progress: Double?
        public var step: String?
        public var message: String?
        public var path: String?
    }

    case ready(ffmpeg: String)
    case cards([String])
    case scanning(done: Int, total: Int)
    case plan(Plan)
    case saving([VideoProgress])
    case video(Update)
    case finished(saved: Int, failed: Int, stopped: String?)
    case cancelled(during: String)
    case problem(during: String, message: String)

    public init?(line: Data) {
        struct Head: Decodable { var event: String }
        struct Body: Decodable {
            struct Item: Decodable { var name: String; var size: Int64 }
            var ffmpeg: String?
            var cards: [String]?
            var done: Int?
            var total: Int?
            var videos: [Item]?
            var saved: Int?
            var failed: Int?
            var stopped: String?
            var during: String?
            var message: String?
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let head = try? decoder.decode(Head.self, from: line) else { return nil }
        if head.event == "plan" {
            guard let plan = try? decoder.decode(Plan.self, from: line) else { return nil }
            self = .plan(plan)
            return
        }
        if head.event == "video" {
            guard let update = try? decoder.decode(Update.self, from: line) else { return nil }
            self = .video(update)
            return
        }
        guard let body = try? decoder.decode(Body.self, from: line) else { return nil }
        switch head.event {
        case "ready": self = .ready(ffmpeg: body.ffmpeg ?? "")
        case "cards": self = .cards(body.cards ?? [])
        case "scanning": self = .scanning(done: body.done ?? 0, total: body.total ?? 0)
        case "saving": self = .saving((body.videos ?? []).map { VideoProgress(name: $0.name, size: $0.size) })
        case "finished": self = .finished(saved: body.saved ?? 0, failed: body.failed ?? 0, stopped: body.stopped)
        case "cancelled": self = .cancelled(during: body.during ?? "")
        case "problem": self = .problem(during: body.during ?? "", message: body.message ?? "")
        default: return nil
        }
    }
}

/// Splits a byte stream into lines, however the pipe chops it up.
public struct LineSplitter {
    private var buffer = Data()
    public init() {}

    public mutating func add(_ data: Data) -> [Data] {
        buffer.append(data)
        var lines: [Data] = []
        while let end = buffer.firstIndex(of: 0x0A) {
            lines.append(Data(buffer[buffer.startIndex..<end]))
            buffer = Data(buffer[buffer.index(after: end)...])
        }
        return lines
    }
}

/// Runs engine.py and turns its output into events, delivered in order on the main queue.
/// The engine stops by itself when this process goes away, because its input closes.
public final class EngineClient {
    public struct Location: Sendable {
        public var python: URL
        public var script: URL
        public init(python: URL, script: URL) {
            self.python = python
            self.script = script
        }

        /// The copy inside the app, or VIDEOMERGER_PYTHON and VIDEOMERGER_ENGINE while developing.
        public static func find(bundle: Bundle = .main, environment: [String: String] = ProcessInfo.processInfo.environment) -> Location? {
            if let python = environment["VIDEOMERGER_PYTHON"], let script = environment["VIDEOMERGER_ENGINE"] {
                return Location(python: URL(fileURLWithPath: python), script: URL(fileURLWithPath: script))
            }
            guard let root = bundle.resourceURL?.appending(path: "engine") else { return nil }
            let found = Location(python: root.appending(path: "python/bin/python3"),
                                 script: root.appending(path: "app/engine.py"))
            return FileManager.default.isExecutableFile(atPath: found.python.path) ? found : nil
        }
    }

    private let process = Process()
    private let input = Pipe()
    private let writer = DispatchQueue(label: "engine.input")

    public init(at location: Location, onEvent: @escaping (Event) -> Void, onExit: @escaping () -> Void) throws {
        signal(SIGPIPE, SIG_IGN)
        let output = Pipe()
        process.executableURL = location.python
        process.arguments = ["-u", location.script.path]
        var environment = ProcessInfo.processInfo.environment
        for key in ["PYTHONHOME", "PYTHONPATH", "IMAGEIO_FFMPEG_EXE"] { environment[key] = nil }
        // Writing caches inside the app would break its signature.
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        process.standardInput = input
        process.standardOutput = output
        try process.run()

        let handle = output.fileHandleForReading
        Thread.detachNewThread {
            var splitter = LineSplitter()
            while case let data = handle.availableData, !data.isEmpty {
                let events = splitter.add(data).compactMap(Event.init(line:))
                if !events.isEmpty { DispatchQueue.main.async { events.forEach(onEvent) } }
            }
            DispatchQueue.main.async(execute: onExit)
        }
    }

    public func send(_ command: Command) {
        let handle = input.fileHandleForWriting
        writer.async { try? handle.write(contentsOf: command.line()) }
    }

    /// Closes the engine's input. It cancels, tidies up, and exits.
    public func close() {
        let handle = input.fileHandleForWriting
        writer.sync { try? handle.close() }
    }

    public func waitForExit(seconds: Double) {
        let deadline = Date.now + seconds
        while process.isRunning, Date.now < deadline { usleep(20_000) }
    }
}
