import Foundation

public enum Format {
    private static let parser: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter
    }()

    public static func date(_ text: String) -> Date? { parser.date(from: text) }

    /// "Thursday, May 14, 2026"
    public static func longDay(_ text: String) -> String {
        date(text)?.formatted(.dateTime.weekday(.wide).month(.wide).day().year()) ?? text
    }

    /// "Thu, May 14"
    public static func shortDay(_ text: String) -> String {
        date(text)?.formatted(.dateTime.weekday(.abbreviated).month(.abbreviated).day()) ?? text
    }

    /// "May 2026"
    public static func month(_ text: String) -> String {
        date(text)?.formatted(.dateTime.month(.wide).year()) ?? text
    }

    public static func size(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }

    /// "0:42", "12:05", "1:03:20"
    public static func length(_ seconds: Double) -> String {
        let total = Int(seconds.rounded())
        let (hours, minutes, rest) = (total / 3600, total / 60 % 60, total % 60)
        return hours > 0 ? String(format: "%d:%02d:%02d", hours, minutes, rest) : String(format: "%d:%02d", minutes, rest)
    }

    public static func count(_ number: Int, _ word: String) -> String {
        "\(number) \(word)\(number == 1 ? "" : "s")"
    }

    public static func remaining(_ seconds: Double) -> String {
        if seconds < 60 { return "Less than a minute left" }
        let minutes = Int((seconds / 60).rounded())
        return minutes < 60 ? "About \(minutes) min left" : "About \(minutes / 60) hr \(minutes % 60) min left"
    }

    /// The drive a path is on ("My Passport"), or the folder name on this Mac.
    public static func place(_ path: String) -> String {
        let parts = URL(fileURLWithPath: path).pathComponents
        return parts.count > 2 && parts[1] == "Volumes" ? parts[2] : (parts.last ?? path)
    }
}

public extension Array where Element == VideoProgress {
    /// 0 to 1, weighted by size. Failed videos count as finished.
    var overall: Double {
        let total = reduce(0) { $0 + Double(Swift.max($1.size, 1)) }
        guard total > 0 else { return 0 }
        return reduce(0) { sum, video in
            let share = video.state == .done || video.state == .failed ? 1 : video.progress
            return sum + share * Double(Swift.max(video.size, 1))
        } / total
    }

    mutating func apply(_ update: Event.Update) {
        guard let index = firstIndex(where: { $0.name == update.name }) else { return }
        self[index].state = update.state
        if let progress = update.progress { self[index].progress = progress }
        if let step = update.step { self[index].step = step }
        if let message = update.message { self[index].message = message }
        if let path = update.path { self[index].path = path }
    }
}
