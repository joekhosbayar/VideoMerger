import AppKit
import AuthenticationServices
import VideoMergerCore

/// Which Google client this build signs in with, and where its data lives.
struct GoogleSetup {
    var clientID: String
    var tokens: TokenStore
    var servers: YouTube.Servers
    var record: URL

    static var current: GoogleSetup? {
        #if DEBUG
        // Development only: a fake YouTube on this Mac (Tests/Support/fake_youtube.py).
        if let fake = ProcessInfo.processInfo.environment["VIDEOMERGER_FAKE_YOUTUBE"], let url = URL(string: fake) {
            return GoogleSetup(clientID: "1-fake.apps.googleusercontent.com", tokens: MemoryTokenStore("refresh"), servers: .init(all: url),
                               record: FileManager.default.temporaryDirectory.appending(path: "videomerger-fake-uploads.json"))
        }
        #endif
        guard let id = Bundle.main.object(forInfoDictionaryKey: "GoogleClientID") as? String,
              id.hasSuffix(".apps.googleusercontent.com") else { return nil }
        return GoogleSetup(clientID: id, tokens: KeychainTokenStore(), servers: .init(),
                           record: URL.applicationSupportDirectory.appending(path: "VideoMerger/uploads.json"))
    }
}

/// Google's sign-in page in the default browser, so existing sign-ins and passkeys work.
@MainActor
final class SignInWindow: NSObject, ASWebAuthenticationPresentationContextProviding {
    private var session: ASWebAuthenticationSession?

    /// Gives nil when the person closes the page.
    init(_ request: SignInRequest, done: @escaping @MainActor (Result<URL?, Error>) -> Void) {
        super.init()
        let session = ASWebAuthenticationSession(url: request.url, callbackURLScheme: request.scheme) { url, error in
            let cancelled = (error as? ASWebAuthenticationSessionError)?.code == .canceledLogin
            DispatchQueue.main.async {
                if let error, !cancelled { done(.failure(error)) } else { done(.success(url)) }
            }
        }
        session.presentationContextProvider = self
        self.session = session
        if !session.start() { done(.failure(YouTubeError.refused("The sign-in page could not open. Try again."))) }
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        NSApp.keyWindow ?? NSApp.windows.first { $0.isVisible } ?? ASPresentationAnchor()
    }
}
