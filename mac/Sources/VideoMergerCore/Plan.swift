import Foundation

/// What the engine found and proposes to save. Mirrors engine.py's "plan" event.
public struct Plan: Decodable, Equatable, Sendable {
    public var source: String
    public var archive: String
    public var archiveProblem: String?
    public var free: Int64?
    public var photos: Int
    public var duplicates: Int
    public var days: [Day]

    public func day(_ date: String?) -> Day? { days.first { $0.date == date } }

    public struct Day: Decodable, Equatable, Identifiable, Sendable {
        /// ready: will be saved. held: the drive already has this date.
        /// saved: nothing new. empty: every remaining clip is left out or unreadable.
        public enum Status: String, Decodable, Sendable { case ready, held, saved, empty }

        public var date: String
        public var status: Status
        public var mixed: Bool
        public var combined: Bool
        public var differences: [String]
        public var existing: [String]
        public var videos: [Video]
        public var clips: [Clip]
        public var id: String { date }

        public func clips(in video: Video) -> [Clip] {
            let ids = Set(video.clips)
            return clips.filter { ids.contains($0.id) }
        }

        public func clips(_ state: Clip.State) -> [Clip] { clips.filter { $0.state == state } }

        /// The clips this day would save, or all of them when there is nothing to save.
        public var counted: [Clip] {
            let new = clips(.new)
            return new.isEmpty ? clips : new
        }
    }

    public struct Video: Decodable, Equatable, Identifiable, Sendable {
        public var name: String
        public var path: String
        public var clips: [String]
        public var encode: Bool
        public var id: String { name }
    }

    public struct Clip: Decodable, Equatable, Identifiable, Sendable {
        public enum State: String, Decodable, Sendable { case new, saved, broken, excluded }

        public var id: String
        public var name: String
        public var path: String
        public var size: Int64
        public var time: Double
        public var state: State
        public var problem: String?
        public var file: String?
        public var dateUncertain: Bool
        public var duration: Double
        public var width: Int
        public var height: Int
        public var fps: Double
        public var bitDepth: Int
        public var url: URL { URL(fileURLWithPath: path) }

        /// For example "4K portrait, 10-bit".
        public var format: String {
            guard width > 0 else { return "" }
            let shape = width > height ? "" : width == height ? " square" : " portrait"
            let short = min(width, height), long = max(width, height)
            let size = long >= 3800 && short >= 2100 ? "4K" : "\(short)p"
            return size + shape + (bitDepth > 8 ? ", \(bitDepth)-bit" : "")
        }
    }
}

public extension Collection where Element == Plan.Clip {
    var totalSize: Int64 { reduce(0) { $0 + $1.size } }
    var totalDuration: Double { reduce(0) { $0 + $1.duration } }
}
