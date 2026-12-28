import CryptoKit
import Foundation

public enum Privacy: String, Codable, CaseIterable, Sendable {
    case `private`, unlisted
}

public struct Channel: Codable, Equatable, Sendable {
    public var id: String
    public var name: String
    public var uploads: String
}

public enum YouTubeError: Error, Equatable {
    /// The sign-in was revoked or expired.
    case signedOut
    /// The daily upload or request limit. Trying again later works.
    case limit
    /// Network trouble or a YouTube outage. Trying again soon works.
    case unreachable
    /// The upload session no longer exists; start this file over.
    case sessionLost
    /// The video file could not be read, usually because the drive went away.
    case fileUnavailable
    case refused(String)
}

/// Where the refresh token lives. The app uses the Keychain, tests use memory.
public protocol TokenStore: AnyObject {
    var refreshToken: String? { get set }
}

public final class MemoryTokenStore: TokenStore {
    public var refreshToken: String?
    public init(_ token: String? = nil) { refreshToken = token }
}

public final class KeychainTokenStore: TokenStore {
    private let query: [CFString: Any] = [kSecClass: kSecClassGenericPassword,
                                          kSecAttrService: "com.joekhosbayar.videomerger.youtube",
                                          kSecAttrAccount: "refresh-token"]
    private var cached: String?
    private var loaded = false
    public init() {}

    public var refreshToken: String? {
        get {
            if !loaded {
                var result: CFTypeRef?
                let read = query.merging([kSecReturnData: true]) { $1 }
                if SecItemCopyMatching(read as CFDictionary, &result) == errSecSuccess, let data = result as? Data {
                    cached = String(decoding: data, as: UTF8.self)
                }
                loaded = true
            }
            return cached
        }
        set {
            cached = newValue
            loaded = true
            SecItemDelete(query as CFDictionary)
            if let newValue {
                let add = query.merging([kSecValueData: Data(newValue.utf8), kSecAttrLabel: "VideoMerger YouTube sign-in"]) { $1 }
                SecItemAdd(add as CFDictionary, nil)
            }
        }
    }
}

/// The browser half of signing in: OAuth for installed apps with PKCE and no client secret.
/// https://developers.google.com/identity/protocols/oauth2/native-app
public struct SignInRequest: Sendable {
    /// Upload videos, and read the channel's name and titles so nothing is uploaded twice.
    public static let scopes = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]

    public let clientID: String
    public let verifier = Self.random(48)
    public let state = Self.random(24)

    public init(clientID: String) { self.clientID = clientID }

    /// "123-abc.apps.googleusercontent.com" becomes "com.googleusercontent.apps.123-abc".
    public var scheme: String { clientID.split(separator: ".").reversed().joined(separator: ".") }
    public var redirect: String { "\(scheme):/oauth2redirect" }

    public var url: URL {
        let challenge = Self.base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
        var parts = URLComponents(string: "https://accounts.google.com/o/oauth2/v2/auth")!
        parts.queryItems = [
            .init(name: "client_id", value: clientID), .init(name: "redirect_uri", value: redirect),
            .init(name: "response_type", value: "code"), .init(name: "scope", value: Self.scopes.joined(separator: " ")),
            .init(name: "code_challenge", value: challenge), .init(name: "code_challenge_method", value: "S256"),
            .init(name: "state", value: state), .init(name: "prompt", value: "select_account"),
        ]
        return parts.url!
    }

    /// The one-time code, or an error if the person said no or the answer isn't ours.
    public func code(from callback: URL) throws -> String {
        let items = URLComponents(url: callback, resolvingAgainstBaseURL: false)?.queryItems ?? []
        func value(_ name: String) -> String? { items.first { $0.name == name }?.value }
        guard value("state") == state else { throw YouTubeError.refused("The sign-in answer did not match. Try again.") }
        guard let code = value("code") else {
            throw YouTubeError.refused(value("error") == "access_denied" ? "YouTube access was not allowed." : "Google could not sign you in.")
        }
        return code
    }

    static func random(_ count: Int) -> String {
        base64URL(Data((0..<count).map { _ in UInt8.random(in: .min ... .max) }))
    }

    static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}

/// The few YouTube requests the app makes.
public actor YouTube {
    public struct Servers: Sendable {
        public var accounts = URL(string: "https://oauth2.googleapis.com")!
        public var api = URL(string: "https://www.googleapis.com")!
        public init() {}
        public init(all url: URL) {
            accounts = url
            api = url
        }
    }

    public struct UploadStatus: Sendable, Equatable {
        public var finished: Bool
        public var problem: String?
    }

    public enum Step: Sendable, Equatable {
        case partial(next: Int64)
        case complete(id: String, privacy: String)
    }

    private let clientID: String
    private let servers: Servers
    private let tokens: TokenStore
    private let session: URLSession
    private var access: (token: String, expires: Date)?

    public init(clientID: String, tokens: TokenStore, servers: Servers = Servers()) {
        self.clientID = clientID
        self.tokens = tokens
        self.servers = servers
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 90
        configuration.timeoutIntervalForResource = 6 * 3600
        session = URLSession(configuration: configuration)
    }

    // MARK: Signing in

    public func finishSignIn(_ request: SignInRequest, callback: URL) async throws {
        let answer = try await token(["grant_type": "authorization_code", "code": request.code(from: callback),
                                      "code_verifier": request.verifier, "redirect_uri": request.redirect])
        guard let refresh = answer.refresh_token else { throw YouTubeError.refused("Google did not finish the sign-in. Try again.") }
        let granted = Set((answer.scope ?? "").split(separator: " ").map(String.init))
        guard granted.isSuperset(of: SignInRequest.scopes) else {
            access = nil
            throw YouTubeError.refused("Both YouTube boxes need to be ticked on Google’s page. Connect again and tick them.")
        }
        tokens.refreshToken = refresh
    }

    public func signOut() async {
        if let token = tokens.refreshToken {
            var request = URLRequest(url: servers.accounts.appending(path: "revoke"))
            request.httpMethod = "POST"
            request.httpBody = Self.form(["token": token])
            _ = try? await session.data(for: request)
        }
        tokens.refreshToken = nil
        access = nil
    }

    private struct TokenAnswer: Decodable {
        var access_token: String
        var expires_in: Double
        var refresh_token: String?
        var scope: String?
    }

    private func token(_ fields: [String: String]) async throws -> TokenAnswer {
        var request = URLRequest(url: servers.accounts.appending(path: "token"))
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        request.httpBody = Self.form(fields.merging(["client_id": clientID]) { $1 })
        let (data, response) = try await reach { try await self.session.data(for: request) }
        if response.statusCode >= 500 { throw YouTubeError.unreachable }
        guard response.statusCode == 200, let answer = try? JSONDecoder().decode(TokenAnswer.self, from: data) else {
            let reason = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
            if reason == "invalid_grant" { throw YouTubeError.signedOut }
            throw YouTubeError.refused("Google sign-in failed (\(reason ?? "error \(response.statusCode)")).")
        }
        access = (answer.access_token, .now + answer.expires_in - 120)
        return answer
    }

    private func accessToken() async throws -> String {
        if let access, access.expires > .now { return access.token }
        guard let refresh = tokens.refreshToken else { throw YouTubeError.signedOut }
        return try await token(["grant_type": "refresh_token", "refresh_token": refresh]).access_token
    }

    // MARK: Reading

    public func channel() async throws -> Channel {
        struct Answer: Decodable {
            struct Item: Decodable {
                struct Snippet: Decodable { var title: String }
                struct Details: Decodable {
                    struct Lists: Decodable { var uploads: String }
                    var relatedPlaylists: Lists
                }
                var id: String
                var snippet: Snippet
                var contentDetails: Details
            }
            var items: [Item]?
        }
        let answer: Answer = try await get("channels", ["part": "snippet,contentDetails", "mine": "true"])
        guard let item = answer.items?.first else {
            throw YouTubeError.refused("This Google account has no YouTube channel. Create one on youtube.com, then connect again.")
        }
        return Channel(id: item.id, name: item.snippet.title, uploads: item.contentDetails.relatedPlaylists.uploads)
    }

    /// Every title on the channel, by video id.
    public func titles(in channel: Channel) async throws -> [String: String] {
        struct Answer: Decodable {
            struct Item: Decodable {
                struct Snippet: Decodable {
                    struct Resource: Decodable { var videoId: String }
                    var title: String
                    var resourceId: Resource
                }
                var snippet: Snippet
            }
            var items: [Item]?
            var nextPageToken: String?
        }
        var found: [String: String] = [:], page: String?
        repeat {
            var query = ["part": "snippet", "playlistId": channel.uploads, "maxResults": "50"]
            query["pageToken"] = page
            let answer: Answer
            do {
                answer = try await get("playlistItems", query)
            } catch YouTubeError.refused(let message) where message.contains("playlistNotFound") {
                return found // a channel with no uploads yet
            }
            for item in answer.items ?? [] { found[item.snippet.resourceId.videoId] = item.snippet.title }
            page = answer.nextPageToken
        } while page != nil
        return found
    }

    public func status(of id: String) async throws -> UploadStatus {
        struct Answer: Decodable {
            struct Item: Decodable {
                struct Status: Decodable { var uploadStatus: String? }
                var status: Status
            }
            var items: [Item]?
        }
        let answer: Answer = try await get("videos", ["part": "status", "id": id])
        guard let item = answer.items?.first else { return .init(finished: true, problem: "This video is no longer on YouTube.") }
        switch item.status.uploadStatus {
        case "processed": return .init(finished: true)
        case "failed", "rejected", "deleted": return .init(finished: true, problem: "YouTube could not process this video.")
        default: return .init(finished: false)
        }
    }

    private func get<Answer: Decodable>(_ path: String, _ query: [String: String]) async throws -> Answer {
        let url = servers.api.appending(path: "youtube/v3/\(path)")
            .appending(queryItems: query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) })
        let (data, response) = try await authorized(URLRequest(url: url)) { try await self.session.data(for: $0) }
        guard response.statusCode == 200 else { throw Self.error(data, response) }
        guard let answer = try? JSONDecoder().decode(Answer.self, from: data) else { throw YouTubeError.unreachable }
        return answer
    }

    // MARK: Uploading
    // https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol

    /// Opens an upload session and returns its address, which stays valid across restarts.
    public func startUpload(title: String, privacy: Privacy, size: Int64) async throws -> URL {
        var request = URLRequest(url: servers.api.appending(path: "upload/youtube/v3/videos").appending(queryItems: [
            .init(name: "uploadType", value: "resumable"), .init(name: "part", value: "snippet,status"),
            .init(name: "notifySubscribers", value: "false"),
        ]))
        request.httpMethod = "POST"
        request.setValue("application/json; charset=UTF-8", forHTTPHeaderField: "Content-Type")
        request.setValue(String(size), forHTTPHeaderField: "X-Upload-Content-Length")
        request.setValue("video/*", forHTTPHeaderField: "X-Upload-Content-Type")
        // Leaving privacyStatus out would make the video public.
        request.httpBody = try JSONSerialization.data(withJSONObject: ["snippet": ["title": title], "status": ["privacyStatus": privacy.rawValue]])
        let (data, response) = try await authorized(request) { try await self.session.data(for: $0) }
        guard response.statusCode == 200, let location = response.value(forHTTPHeaderField: "Location"), let url = URL(string: location) else {
            throw Self.error(data, response)
        }
        return url
    }

    /// Asks how much of the file arrived. Also gives the finished video if the last answer was lost.
    public func resumeUpload(_ upload: URL, size: Int64) async throws -> Step {
        try await put(upload, Data(), range: "bytes */\(size)") { _ in }
    }

    public func sendChunk(_ upload: URL, _ chunk: Data, at offset: Int64, size: Int64,
                          progress: @escaping @Sendable (Int64) -> Void) async throws -> Step {
        try await put(upload, chunk, range: "bytes \(offset)-\(offset + Int64(chunk.count) - 1)/\(size)", progress: progress)
    }

    private func put(_ url: URL, _ body: Data, range: String, progress: @escaping @Sendable (Int64) -> Void) async throws -> Step {
        struct Video: Decodable {
            struct Status: Decodable { var privacyStatus: String }
            var id: String
            var status: Status
        }
        var request = URLRequest(url: url)
        request.httpMethod = "PUT"
        request.setValue("video/*", forHTTPHeaderField: "Content-Type")
        request.setValue(range, forHTTPHeaderField: "Content-Range")
        let watcher = SendWatcher(progress)
        let (data, response) = try await authorized(request) {
            try await self.session.upload(for: $0, from: body, delegate: watcher)
        }
        switch response.statusCode {
        case 200, 201:
            guard let video = try? JSONDecoder().decode(Video.self, from: data) else { throw YouTubeError.unreachable }
            return .complete(id: video.id, privacy: video.status.privacyStatus)
        case 308:
            // "bytes=0-999" means the next byte is 1000. No header means nothing arrived.
            let last = response.value(forHTTPHeaderField: "Range")?.split(separator: "-").last.flatMap { Int64($0) }
            return .partial(next: last.map { $0 + 1 } ?? 0)
        case 404, 410: throw YouTubeError.sessionLost
        default: throw Self.error(data, response)
        }
    }

    // MARK: Plumbing

    private typealias Answer = (Data, HTTPURLResponse)

    /// Adds the access token, and refreshes it once if YouTube says it is stale.
    private func authorized(_ request: URLRequest, _ send: (URLRequest) async throws -> (Data, URLResponse)) async throws -> Answer {
        var request = request
        for attempt in 0..<2 {
            request.setValue("Bearer \(try await accessToken())", forHTTPHeaderField: "Authorization")
            let answer = try await reach { try await send(request) }
            if answer.1.statusCode != 401 { return answer }
            access = nil
            if attempt == 1 { throw Self.error(answer.0, answer.1) }
        }
        throw YouTubeError.signedOut
    }

    private func reach(_ send: () async throws -> (Data, URLResponse)) async throws -> Answer {
        do {
            let (data, response) = try await send()
            guard let http = response as? HTTPURLResponse else { throw YouTubeError.unreachable }
            return (data, http)
        } catch is URLError {
            try Task.checkCancellation()
            throw YouTubeError.unreachable
        }
    }

    static func error(_ data: Data, _ response: HTTPURLResponse) -> YouTubeError {
        struct Body: Decodable {
            struct Problem: Decodable {
                struct Item: Decodable { var reason: String? }
                var message: String?
                var errors: [Item]?
            }
            var error: Problem
        }
        let problem = (try? JSONDecoder().decode(Body.self, from: data))?.error
        let reason = problem?.errors?.first?.reason ?? ""
        switch reason {
        case "quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded": return .limit
        case "youtubeSignupRequired":
            return .refused("This Google account has no YouTube channel. Create one on youtube.com, then connect again.")
        default: break
        }
        if response.statusCode == 429 { return .limit }
        if response.statusCode == 401 { return .signedOut }
        if response.statusCode >= 500 { return .unreachable }
        return .refused("YouTube said: \(problem?.message ?? "error \(response.statusCode)")" + (reason.isEmpty ? "" : " (\(reason))"))
    }

    private static func form(_ fields: [String: String]) -> Data {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
        return Data(fields.map { "\($0.key)=\($0.value.addingPercentEncoding(withAllowedCharacters: allowed)!)" }.joined(separator: "&").utf8)
    }
}

private final class SendWatcher: NSObject, URLSessionTaskDelegate, Sendable {
    private let progress: @Sendable (Int64) -> Void
    init(_ progress: @escaping @Sendable (Int64) -> Void) { self.progress = progress }

    func urlSession(_ session: URLSession, task: URLSessionTask, didSendBodyData bytesSent: Int64,
                    totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
        progress(totalBytesSent)
    }
}
