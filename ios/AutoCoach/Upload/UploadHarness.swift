#if DEBUG
import Foundation
import os
import Supabase
import SwiftUI

/// Runs the shipping sheet/controller against an in-process HTTP fixture.
/// There is no stored login, and every session uses this protocol exclusively.
struct UploadHarness: View {
    @State private var controller: DocumentUploadController
    private let auth: AuthStore
    private let api: APIClient
    private let sampleURL: URL
    private let sheetOnly: Bool
    private let onDocumentReady: (String) -> Void

    init(sheetOnly: Bool = false, onDocumentReady: @escaping (String) -> Void = { _ in }) {
        self.sheetOnly = sheetOnly
        self.onDocumentReady = onDocumentReady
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
        self.api = api
        auth = AuthStore(supabase: supabase)
        _controller = State(initialValue: DocumentUploadController(
            api: api, supabase: supabase,
            uploader: .init(baseURL: baseURL, apiKey: "fixture-publishable", configuration: configuration),
            timing: .init(processingTimeout: ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_RESULT"] == "timeout"
                          ? .seconds(10) : .seconds(120))
        ))
        sampleURL = FileManager.default.temporaryDirectory.appendingPathComponent(
            ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_FILENAME"] ?? "Study notes.pdf"
        )
        // Only the sample action uses this file. Choose file still opens Files.
        try? Data("%PDF-1.4\nAutoCoach upload fixture\n%%EOF".utf8).write(to: sampleURL)
    }

    var body: some View {
        if !sheetOnly, ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_LIBRARY"] == "1" {
            MainTabView(auth: auth, api: api)
        } else {
            sheet
        }
    }

    private var sheet: some View {
        UploadSheet(controller: controller, onDocumentReady: onDocumentReady)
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
    private struct State {
        var polls = 0
        var registered: RegisterDocumentRequest?
        var reviewFetches = 0
        var reviewStarted = false
    }
    private static let state = OSAllocatedUnfairLock(initialState: State())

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
            let validKey = request.url!.lastPathComponent.range(
                of: #"^[A-Za-z0-9!.*'() &$=@;:+,?-]+$"#, options: .regularExpression
            ) != nil
            statusCode = !validKey ? 400 : (result == "storage-failed" ? 500 : 200)
            delay = result == "slow-upload" ? 30 : 8
        } else if path == "/documents" {
            let registered = Self.state.withLock { $0.registered }
            body = try! JSONEncoder().encode(DocumentListResponse(documents: registered.map {
                [Self.document($0, status: result == "timeout" ? "processing" : "ready")]
            } ?? []))
            delay = 0
        } else if path == "/documents/progress/summary" {
            body = Data(#"{"documents":[]}"#.utf8)
            delay = 0
        } else if path == "/documents/22222222-2222-2222-2222-222222222222/concepts" {
            body = try! JSONEncoder().encode(DocumentConceptsResponse(
                document_id: "22222222-2222-2222-2222-222222222222",
                concepts: [Concept(id: "33333333-3333-3333-3333-333333333333",
                                   concept_name: "Retrieval practice", concept_description: nil,
                                   importance_score: 0.9, is_core: true, parent_concept_id: nil,
                                   created_at: "2026-12-07T00:00:00Z", mastery_score: 0,
                                   times_tested: 0, times_correct: 0, last_tested_at: nil, mastered_at: nil)]
            ))
            delay = 0
        } else if path == "/documents/22222222-2222-2222-2222-222222222222/progress" {
            body = try! JSONEncoder().encode(DocumentProgress(
                document_id: "22222222-2222-2222-2222-222222222222", document_title: nil,
                mastery_percent: 0, concepts_total: 1, concepts_practiced: 0,
                weak_concepts_count: 1, mastered_concepts_count: 0, milestone: "none"
            ))
            delay = 0
        } else if path == "/review/today" {
            // The queue changes like the server's, so every reload is visible:
            // before a review each fetch has one concept fewer than the last
            // (the strongest mastered elsewhere; Today fetches too, so tests
            // read the current count rather than assume it), and once a review
            // session starts only the one it did not cover remains. The answer
            // is fixed when the request arrives, so a slow one carries stale data.
            // REVIEW_FIXTURE=empty: nothing due. REVIEW_FIXTURE=race: fetches
            // before the review answer after 6 s, behind the post-review reload.
            let fixture = ProcessInfo.processInfo.environment["REVIEW_FIXTURE"]
            let (fetch, started) = Self.state.withLock { state in
                state.reviewFetches += 1
                return (state.reviewFetches, state.reviewStarted)
            }
            let pool: [(String, Int)] = [
                ("Vector clocks", 0), ("Consistent hashing", 12), ("Write-ahead logging", 34),
                ("Gossip protocols", 41), ("Merkle trees", 47), ("Quorum reads", 58),
                ("Leader election", 71), ("Two-phase commit", 74),
            ]
            let queue = started ? [("Quorum reads", 58)] : Array(pool.prefix(max(pool.count - (fetch - 1), 3)))
            let concepts = (fixture == "empty" ? [] : queue).enumerated().map { index, concept in
                DueConcept(id: "c\(index)", name: concept.0, document_id: "22222222-2222-2222-2222-222222222222",
                           mastery_score: Double(concept.1) / 100, mastery_percent: concept.1)
            }
            body = try! JSONEncoder().encode(ReviewTodayResponse(
                count: concepts.count, due_concepts: concepts, rules: [:]))
            delay = fixture == "race" && !started ? 6 : 0.6
        } else if path == "/quiz/sessions", request.httpMethod == "POST" {
            Self.state.withLock { $0.reviewStarted = true }
            let question = Question(question_id: "q1", question_number: 1, total_questions: 5,
                                    question_type: "text_tf",
                                    question_text: "Consistent hashing remaps only a fraction of keys when a node joins.",
                                    options: nil, difficulty: "medium")
            body = try! JSONEncoder().encode(SessionCreateResponse(
                session_id: "44444444-4444-4444-4444-444444444444",
                document_id: "22222222-2222-2222-2222-222222222222",
                difficulty: "medium", total_questions: 5, first_question: question))
            delay = 1
        } else if path == "/documents/register" || request.httpMethod == "GET" {
            let isPoll = request.httpMethod == "GET"
            let count = isPoll ? Self.state.withLock { $0.polls += 1; return $0.polls } : 0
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
                if !isPoll, let data = requestBody(),
                   let registration = try? JSONDecoder().decode(RegisterDocumentRequest.self, from: data) {
                    Self.state.withLock { $0.registered = registration }
                }
                guard let registration = Self.state.withLock({ $0.registered }) else {
                    client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
                    return
                }
                body = try! JSONEncoder().encode(Self.document(registration, status: status))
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

    private static func document(_ registration: RegisterDocumentRequest, status: String) -> Document {
        Document(id: "22222222-2222-2222-2222-222222222222", filename: registration.filename,
                 file_type: registration.file_type, file_size: registration.file_size,
                 status: status, ai_title: nil, session_id: nil, concept_count: nil,
                 created_at: "2026-12-07T00:00:00Z")
    }

    private func requestBody() -> Data? {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var body = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            body.append(buffer, count: count)
        }
        return body
    }
}
#endif
