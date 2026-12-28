import CryptoKit
import XCTest
@testable import VideoMergerCore

/// Runs the real networking code against Tests/Support/fake_youtube.py.
@MainActor
final class UploadTests: XCTestCase {
    private var server: Process!
    private var input: Pipe!
    private var base: URL!
    private var folder: URL!
    private var tokens: MemoryTokenStore!

    override func setUp() async throws {
        folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        server = Process()
        input = Pipe()
        let output = Pipe()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = [URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "../Support/fake_youtube.py").path]
        server.standardInput = input
        server.standardOutput = output
        try server.run()
        let port = String(decoding: output.fileHandleForReading.availableData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        base = URL(string: "http://127.0.0.1:\(port)")!
        tokens = MemoryTokenStore()
    }

    override func tearDown() async throws {
        try input.fileHandleForWriting.close()
        server.terminate()
        try? FileManager.default.removeItem(at: folder)
    }

    private func uploader() -> Uploader {
        Uploader(youtube: YouTube(clientID: "1-a.apps.googleusercontent.com", tokens: tokens, servers: .init(all: base)),
                 file: folder.appending(path: "uploads.json"), chunk: 1 << 20, patience: 0.01)
    }

    private func connected() async throws -> Uploader {
        let uploader = uploader()
        let request = SignInRequest(clientID: "1-a.apps.googleusercontent.com")
        try await uploader.finishSignIn(request, callback: URL(string: "\(request.redirect)?code=c&state=\(request.state)")!)
        return uploader
    }

    private func control(_ settings: [String: Any]) async throws {
        var request = URLRequest(url: base.appending(path: "control"))
        request.httpMethod = "POST"
        request.httpBody = try JSONSerialization.data(withJSONObject: settings)
        _ = try await URLSession.shared.data(for: request)
    }

    private struct State: Decodable {
        struct Video: Decodable { var id, title, privacy, query, sha: String }
        var videos: [Video]
    }

    private func arrived() async throws -> [State.Video] {
        let (data, _) = try await URLSession.shared.data(from: base.appending(path: "state"))
        return try JSONDecoder().decode(State.self, from: data).videos
    }

    @discardableResult
    private func video(_ name: String, size: Int = 3_500_001) throws -> (path: String, sha: String) {
        let data = Data((0..<size).map { UInt8(truncatingIfNeeded: $0 &* 31 ^ $0 >> 8) })
        let url = folder.appending(path: name)
        try data.write(to: url)
        return (url.path, SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined())
    }

    private func wait(_ what: String = "condition", _ done: () -> Bool) async throws {
        for _ in 0..<1000 {
            if done() { return }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTFail("Timed out waiting for \(what)")
    }

    func testUploadsPrivatelyAndExactly() async throws {
        let uploader = try await connected()
        let file = try video("2026-05-13_02.mp4")
        uploader.add(file.path, privacy: .private)
        uploader.add(file.path, privacy: .private)
        try await wait { uploader.uploads.first?.processed == true }
        let videos = try await arrived()
        XCTAssertEqual(videos.count, 1)
        XCTAssertEqual(videos[0].title, "2026 05 13 (2)")
        XCTAssertEqual(videos[0].privacy, "private")
        XCTAssertEqual(videos[0].sha, file.sha)
        XCTAssertTrue(videos[0].query.contains("notifySubscribers=false"))
        XCTAssertEqual(uploader.channel?.name, "Family Videos")
        XCTAssertEqual(tokens.refreshToken, "refresh")
        // Finished files are never sent again, even after a restart.
        let again = self.uploader()
        again.add(file.path, privacy: .private)
        XCTAssertEqual(again.uploads.count, 1)
        XCTAssertFalse(again.active)
    }

    func testSurvivesDropsStaleTokensAndLostAnswers() async throws {
        let uploader = try await connected()
        let faults: [[String: Any]] = [["drop_at": 1_600_000], ["expire": 1], ["lose_answer": true], ["lose_sessions": true]]
        for (index, fault) in faults.enumerated() {
            try await control(fault)
            let file = try video("2026-05-1\(index).mp4")
            uploader.add(file.path, privacy: .private)
            try await wait("\(fault)") { uploader.uploads[index].state == .done }
            let videos = try await arrived()
            XCTAssertEqual(videos.count, index + 1, "\(fault) must give exactly one video")
            XCTAssertEqual(videos.last?.sha, file.sha)
        }
    }

    func testResumesAfterQuitting() async throws {
        let first = try await connected()
        let file = try video("2026-05-13.mp4", size: 5_000_000)
        try await control(["drop_at": 2_200_000])
        first.add(file.path, privacy: .private)
        try await wait { first.pause == .internet || first.uploads[0].sent > 2_000_000 }
        await first.stop()
        let second = uploader()
        XCTAssertTrue(second.active)
        second.kick()
        try await wait { second.uploads[0].state == .done }
        let videos = try await arrived()
        XCTAssertEqual(videos.map(\.sha), [file.sha])
    }

    func testWaitsForTheDrive() async throws {
        let uploader = try await connected()
        let file = try video("2026-05-13.mp4")
        let away = folder.appending(path: "away.mp4").path
        try await control(["fail": [503, "backendError"], "fail_count": 1])
        uploader.add(file.path, privacy: .unlisted)
        try FileManager.default.moveItem(atPath: file.path, toPath: away)
        try await wait { if case .drive = uploader.pause { true } else { false } }
        try FileManager.default.moveItem(atPath: away, toPath: file.path)
        uploader.kick()
        try await wait { uploader.uploads[0].state == .done }
        let videos = try await arrived()
        XCTAssertEqual(videos.map(\.privacy), ["unlisted"])
    }

    func testHoldsADateAlreadyOnYouTube() async throws {
        try await control(["titles": ["a", "b", "2026 05 13 Beach", "c"]])
        let uploader = try await connected()
        uploader.add(try video("2026-05-13.mp4").path, privacy: .private)
        uploader.add(try video("2026-05-14.mp4").path, privacy: .private)
        uploader.add(try video("2026-05-14_02.mp4").path, privacy: .private)
        try await wait { uploader.uploads.filter { $0.state == .done }.count == 2 }
        XCTAssertEqual(uploader.uploads[0].state, .held)
        XCTAssertEqual(uploader.uploads[0].message, "YouTube already has “2026 05 13 Beach”.")
        uploader.retry(uploader.uploads[0].id)
        try await wait { uploader.uploads[0].state == .done }
    }

    func testLimitsSignOutAndRefusals() async throws {
        let uploader = try await connected()
        try await control(["fail": [400, "uploadLimitExceeded"], "fail_count": 1])
        uploader.add(try video("2026-05-13.mp4").path, privacy: .private)
        try await wait { uploader.pause == .limit }
        uploader.kick()
        try await wait { uploader.uploads[0].state == .done }

        try await control(["fail": [400, "invalidTitle"], "fail_count": 1])
        uploader.add(try video("2026-05-14.mp4").path, privacy: .private)
        try await wait { uploader.uploads[1].state == .failed }
        XCTAssertTrue(uploader.uploads[1].message!.contains("invalidTitle"))

        try await control(["expire": 1, "revoked": true])
        uploader.add(try video("2026-05-15.mp4").path, privacy: .private)
        try await wait { uploader.pause == .signIn }
        XCTAssertEqual(uploader.uploads[2].state, .waiting)
        await uploader.disconnect()
        XCTAssertNil(tokens.refreshToken)
        XCTAssertEqual(uploader.uploads.map(\.state), [.done])
    }

    func testReportsVideosYouTubeCannotProcess() async throws {
        try await control(["upload_status": "failed"])
        let uploader = try await connected()
        uploader.add(try video("2026-05-13.mp4").path, privacy: .private)
        try await wait { uploader.uploads[0].state == .failed }
        XCTAssertEqual(uploader.uploads[0].message, "YouTube could not process this video.")
    }

    func testSignInChecks() async throws {
        let request = SignInRequest(clientID: "123-ab.apps.googleusercontent.com")
        XCTAssertEqual(request.redirect, "com.googleusercontent.apps.123-ab:/oauth2redirect")
        XCTAssertTrue(request.url.absoluteString.contains("code_challenge_method=S256"))
        XCTAssertThrowsError(try request.code(from: URL(string: "x:/y?code=c&state=wrong")!))
        XCTAssertThrowsError(try request.code(from: URL(string: "x:/y?error=access_denied&state=\(request.state)")!))
        // Someone unticks one of the two boxes on Google's page.
        try await control(["scope": "https://www.googleapis.com/auth/youtube.readonly"])
        do {
            _ = try await connected()
            XCTFail("should need both permissions")
        } catch YouTubeError.refused(let message) {
            XCTAssertTrue(message.contains("Both"))
        }
        XCTAssertNil(tokens.refreshToken)
    }

    func testTitles() {
        XCTAssertEqual(Upload.title(for: "/d/2026/2026-05-13.mp4"), "2026 05 13")
        XCTAssertEqual(Upload.title(for: "/d/2026/2026-05-13_12.mts"), "2026 05 13 (12)")
        XCTAssertEqual(Upload.title(for: "/d/road_trip.mp4"), "road_trip")
    }
}
