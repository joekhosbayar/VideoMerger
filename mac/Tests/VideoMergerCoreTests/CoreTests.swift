import XCTest
@testable import VideoMergerCore

final class CoreTests: XCTestCase {
    func testPlanDecodes() throws {
        let line = #"{"event":"plan","source":"/a","archive":"/b","archive_problem":null,"free":5,"photos":2,"duplicates":0,"days":[{"date":"2026-05-14","status":"ready","mixed":true,"differences":["shape"],"combined":false,"existing":[],"videos":[{"name":"2026-05-14.mp4","path":"/b/2026/2026-05-14.mp4","clips":["x.mp4"],"encode":false}],"clips":[{"id":"x.mp4","name":"x.mp4","path":"/a/x.mp4","size":9,"time":1.5,"state":"new","problem":null,"file":null,"date_uncertain":false,"duration":2,"width":1728,"height":3072,"fps":59.94,"bit_depth":10},{"id":"y.mp4","name":"y.mp4","path":"/a/y.mp4","size":9,"time":1.5,"state":"excluded","problem":null,"file":null,"date_uncertain":false,"duration":2,"width":3840,"height":2160,"fps":30,"bit_depth":8}]}]}"#
        guard case .plan(let plan) = Event(line: Data(line.utf8)) else { return XCTFail("not a plan") }
        let day = try XCTUnwrap(plan.day("2026-05-14"))
        XCTAssertEqual(day.clips(in: day.videos[0]).map(\.id), ["x.mp4"])
        XCTAssertEqual(day.counted.count, 1)
        XCTAssertEqual(day.clips.map(\.format), ["1728p portrait, 10-bit", "4K"])
    }

    func testOtherEvents() {
        XCTAssertEqual(Event(line: Data(#"{"event":"scanning","done":1,"total":4}"#.utf8)), .scanning(done: 1, total: 4))
        XCTAssertEqual(Event(line: Data(#"{"event":"finished","saved":2,"failed":1,"stopped":null}"#.utf8)),
                       .finished(saved: 2, failed: 1, stopped: nil))
        XCTAssertNil(Event(line: Data("Traceback".utf8)))
        XCTAssertNil(Event(line: Data(#"{"event":"future"}"#.utf8)))
    }

    func testLinesSurviveAnySplit() {
        let text = Data("one\ntwo é\n\nthree".utf8)
        for size in 1...text.count {
            var splitter = LineSplitter(), lines: [Data] = []
            for start in stride(from: 0, to: text.count, by: size) {
                lines += splitter.add(text[start..<min(start + size, text.count)])
            }
            XCTAssertEqual(lines.map { String(decoding: $0, as: UTF8.self) }, ["one", "two é", ""])
        }
    }

    func testCommandIsOneLine() throws {
        var choices = Choices(archive: "/Volumes/My \"Drive\"\n")
        choices.excluded = ["b", "a"]
        let line = Command.save(dates: ["2026-05-14"], choices).line()
        XCTAssertEqual(line.filter { $0 == 0x0A }.count, 1)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: line) as? [String: Any])
        XCTAssertEqual(body["archive"] as? String, choices.archive)
        XCTAssertEqual(body["excluded"] as? [String], ["a", "b"])
    }

    func testProgress() {
        var videos = [VideoProgress(name: "a", size: 300), VideoProgress(name: "b", size: 100)]
        videos.apply(.init(name: "a", state: .working, progress: 0.5, step: "Joining"))
        XCTAssertEqual(videos.overall, 0.375, accuracy: 0.001)
        videos.apply(.init(name: "a", state: .failed, message: "no"))
        videos.apply(.init(name: "gone", state: .done))
        XCTAssertEqual(videos.overall, 0.75, accuracy: 0.001)
        XCTAssertEqual([VideoProgress]().overall, 0)
    }

    func testFormatting() {
        XCTAssertEqual(Format.length(42), "0:42")
        XCTAssertEqual(Format.length(3800), "1:03:20")
        XCTAssertEqual(Format.place("/Volumes/My Passport/Videos"), "My Passport")
        XCTAssertEqual(Format.place("/Users/me/Movies"), "Movies")
        XCTAssertEqual(Format.remaining(3900), "About 1 hr 5 min left")
        XCTAssertEqual(Format.count(1, "clip"), "1 clip")
    }
}
