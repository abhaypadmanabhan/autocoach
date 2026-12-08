#if DEBUG
import Foundation
import os
import Supabase
import SwiftUI

/// Runs the shipping sheet/controller against an in-process HTTP fixture.
/// There is no stored login, and every session uses this protocol exclusively.
struct UploadHarness: View {
    @State private var controller: DocumentUploadController
    private let sampleURL: URL

    init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadFixtureProtocol.self]
        let baseURL = URL(string: "https://upload-fixture.invalid")!
        let session = URLSession(configuration: configuration)
        let supabase = SupabaseClient(
            supabaseURL: baseURL, supabaseKey: "fixture-publishable",
            options: .init(
                auth: .init(storage: UploadFixtureSession(), autoRefreshToken: false,
                            emitLocalSessionAsInitialSession: true),
                global: .init(session: session)
            )
        )
        let api = APIClient(supabase: supabase, baseURL: baseURL, session: session)
        _controller = State(initialValue: DocumentUploadController(
            api: api, supabase: supabase,
            uploader: .init(baseURL: baseURL, apiKey: "fixture-publishable", configuration: configuration),
            timing: .init(processingTimeout: ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_RESULT"] == "timeout"
                          ? .seconds(10) : .seconds(120))
        ))
        sampleURL = FileManager.default.temporaryDirectory.appendingPathComponent("Study notes.pdf")
        // Only the sample action uses this file. Choose file still opens Files.
        try? Data("%PDF-1.4\nAutoCoach upload fixture\n%%EOF".utf8).write(to: sampleURL)
    }

    var body: some View {
        UploadSheet(controller: controller, onDocumentReady: { _ in })
            .safeAreaInset(edge: .bottom) {
                if controller.phase == .picking {
                    Button("Upload sample PDF") { controller.start(with: sampleURL) }
                        .font(.body)
                        .frame(minHeight: 44)
                        .padding()
                        .frame(maxWidth: .infinity)
                        .background(ACXColor.surface)
                }
            }
    }
}

private struct UploadFixtureSession: AuthLocalStorage {
    func store(key: String, value: Data) throws {}
    func remove(key: String) throws {}
    func retrieve(key: String) throws -> Data? {
        let now = Date()
        let user = User(id: UUID(uuidString: "11111111-1111-1111-1111-111111111111")!,
                        appMetadata: [:], userMetadata: [:], aud: "authenticated",
                        createdAt: now, updatedAt: now)
        return try JSONEncoder().encode(Session(
            accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
            expiresAt: now.timeIntervalSince1970 + 3600, refreshToken: "fixture-refresh", user: user
        ))
    }
}

// URLProtocol inherits unchecked sendability; mutable cross-thread state is locked.
private final class UploadFixtureProtocol: URLProtocol, @unchecked Sendable {
    private let stopped = OSAllocatedUnfairLock(initialState: false)
    private static let polls = OSAllocatedUnfairLock(initialState: 0)

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body: Data
        let delay: Double
        var statusCode = 200
        let result = ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_RESULT"]
        let path = request.url!.path
        if path.hasPrefix("/storage/v1/object/documents/") {
            body = Data("{}".utf8)
            statusCode = result == "storage-failed" ? 500 : 200
            delay = result == "slow-upload" ? 30 : 8
        } else if path == "/documents/register" || request.httpMethod == "GET" {
            let isPoll = request.httpMethod == "GET"
            let count = isPoll ? Self.polls.withLock { $0 += 1; return $0 } : 0
            let terminal = ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_RESULT"] == "failed" ? "failed" : "ready"
            let status = isPoll ? (count > 1 ? terminal : "processing") : "pending"
            let rejection: String?
            switch result {
            case "register-invalid-path": rejection = "Invalid file path"
            case "register-mismatch": rejection = "File type mismatch"
            case "register-missing-file": rejection = "File not found in storage"
            case "register-rejected": rejection = "Registration rejected"
            default: rejection = nil
            }
            if !isPoll, let rejection {
                statusCode = 400
                body = try! JSONEncoder().encode(["detail": rejection])
            } else {
                body = try! JSONEncoder().encode(Document(
                    id: "22222222-2222-2222-2222-222222222222", filename: "Study notes.pdf",
                    file_type: "pdf", file_size: 41, status: status, ai_title: nil,
                    session_id: nil, concept_count: nil, created_at: "2026-12-07T00:00:00Z"
                ))
            }
            delay = isPoll ? (result == "timeout" ? 60 : 8) : (result == "slow-register" ? 20 : 2)
        } else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let responseStatus = statusCode
        DispatchQueue.global().asyncAfter(deadline: .now() + delay) { [self] in
            guard !stopped.withLock({ $0 }) else { return }
            if result == "interrupted", path.hasPrefix("/storage/") {
                client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                return
            }
            let response = HTTPURLResponse(url: request.url!, statusCode: responseStatus,
                                           httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: body)
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    override func stopLoading() { stopped.withLock { $0 = true } }
}
#endif
