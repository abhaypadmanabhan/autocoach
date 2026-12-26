#if DEBUG
import Foundation
import os
import Supabase
import SwiftUI

/// Runs the shipping sheet/controller against an in-process HTTP fixture.
/// There is no stored login, and every session uses this protocol exclusively.
struct UploadHarness: View {
    @State private var controller: DocumentUploadController
    @State private var exportCleanupStatus = ""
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
                auth: .init(storage: UploadFixtureSession(), storageKey: "fixture-session", autoRefreshToken: false,
                            emitLocalSessionAsInitialSession: true),
                global: .init(session: session)
            )
        )
        let auth = AuthStore(supabase: supabase)
        let api = APIClient(supabase: supabase, baseURL: baseURL, session: session, auth: auth)
        let defaults = UserDefaults(suiteName: "uploadHarness")!
        defaults.removePersistentDomain(forName: "uploadHarness")
        let consent = UploadConsent(defaults: defaults)
        if ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_CONSENT"] != "required" { consent.agree(for: "11111111-1111-1111-1111-111111111111") }
        self.api = api
        self.auth = auth
        _controller = State(initialValue: DocumentUploadController(
            api: api, supabase: supabase, consent: consent,
            uploader: .init(configuration: configuration),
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
        if let screen = ProcessInfo.processInfo.environment["STAGE2_SCREEN"] {
            if auth.state == .signedOut, screen == "settings" {
                AuthFlowView(auth: auth)
            } else {
                NavigationStack {
                    switch screen {
                    case "settings", "export-cleanup":
                        SettingsView(auth: auth, api: api)
                            .safeAreaInset(edge: .bottom) {
                                if screen == "export-cleanup" {
                                    VStack {
                                        Button("Check export cleanup") {
                                            let files = try? FileManager.default.contentsOfDirectory(at: AccountDataController.exportDirectory, includingPropertiesForKeys: nil)
                                            exportCleanupStatus = (files?.isEmpty ?? !FileManager.default.fileExists(atPath: AccountDataController.exportDirectory.path)) ? "Export folder is empty" : "Export file remains"
                                        }
                                        Text(exportCleanupStatus)
                                    }.padding().background(ACXColor.surface)
                                }
                            }
                    case "results": ResultsView(sessionId: "unfinished", api: api, onDone: {})
                    case "signup": SignupView(auth: auth)
                    case "apple-age": AppleAgeConfirmationView(auth: auth)
                    default: WelcomeView(auth: auth)
                    }
                }
            }
        } else if !sheetOnly, ProcessInfo.processInfo.environment["UPLOAD_FIXTURE_LIBRARY"] == "1" {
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

private final class UploadFixtureSession: AuthLocalStorage, Sendable {
    private let value: OSAllocatedUnfairLock<[String: Data]>
    init() {
        let now = Date()
        let user = User(id: UUID(uuidString: "11111111-1111-1111-1111-111111111111")!,
                        appMetadata: [:], userMetadata: [:], aud: "authenticated",
                        createdAt: now, updatedAt: now)
        let data = try! JSONEncoder().encode(Session(
            accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
            expiresAt: now.timeIntervalSince1970 + 3600, refreshToken: "fixture-refresh", user: user
        ))
        value = OSAllocatedUnfairLock(initialState: ["fixture-session": data])
    }
    func store(key: String, value: Data) throws { self.value.withLock { $0[key] = value } }
    func remove(key: String) throws { value.withLock { _ = $0.removeValue(forKey: key) } }
    func retrieve(key: String) throws -> Data? { value.withLock { $0[key] } }
}

// URLProtocol inherits unchecked sendability; mutable cross-thread state is locked.
private final class UploadFixtureProtocol: URLProtocol, @unchecked Sendable {
    private let stopped = OSAllocatedUnfairLock(initialState: false)
    private struct State {
        var polls = 0
        var registered: RegisterDocumentRequest?
        var requiredConsent = false
        var registerAttempts = 0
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
        if path == "/documents/upload-url" {
            let shouldRefuse = Self.state.withLock { state in
                if result == "consent-required", !state.requiredConsent {
                    state.requiredConsent = true
                    return true
                }
                return false
            }
            if shouldRefuse {
                statusCode = 403
                let fixture = try! JSONDecoder().decode(FixtureError.self, from: Self.fixture("error.consent-required"))
                body = try! JSONEncoder().encode(fixture.body)
            } else {
                body = Self.fixture("upload-url.response")
            }
            delay = 0
        } else if request.httpMethod == "PUT" {
            body = Data("{}".utf8)
            statusCode = result == "storage-failed" ? 500 : 200
            delay = result == "slow-upload" ? 30 : 8
        } else if path == "/me/export" {
            body = Self.fixture("me-export.response")
            delay = 0
        } else if path == "/me", request.httpMethod == "DELETE" {
            switch result {
            case "delete-failed": statusCode = 500
            case "delete-unknown": statusCode = 502
            case "delete-unauthorized": statusCode = 401
            default: statusCode = 200
            }
            body = statusCode != 200 ? Data("{}".utf8) : Self.fixture(result == "delete-pending" ? "me-delete.pending.response" : "me-delete.response")
            delay = 0
        } else if path == "/auth/v1/logout" {
            body = Data("{}".utf8)
            delay = 0
        } else if path == "/quiz/sessions/unfinished" {
            var session = try! JSONDecoder().decode([String: JSONValue].self, from: Self.fixture("session.unfinished"))
            if case .array(var questions) = session["questions"] {
                for index in [1, 2] {
                    if case .object(var row) = questions[index] {
                        row["correct_answer"] = .string("UNGRaded KEY MUST STAY HIDDEN")
                        row["explanation"] = .string("UNGRaded EXPLANATION MUST STAY HIDDEN")
                        questions[index] = .object(row)
                    }
                }
                session["questions"] = .array(questions)
            }
            body = try! JSONEncoder().encode(session)
            delay = 0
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
            let registrationAttempt = isPoll ? 0 : Self.state.withLock { $0.registerAttempts += 1; return $0.registerAttempts }
            if !isPoll, result == "register-503", registrationAttempt == 1 {
                statusCode = 503
                body = Data("{}".utf8)
            } else if !isPoll, let rejection {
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
            if result == "interrupted", request.httpMethod == "PUT" {
                client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                return
            }
            let response = HTTPURLResponse(url: request.url!, statusCode: responseStatus,
                                           httpVersion: nil, headerFields: ["Content-Disposition": "attachment; filename=\"autocoach-export-2026-12-25.json\""])!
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

    private struct FixtureError: Decodable { let body: JSONValue }

    private static func fixture(_ name: String) -> Data {
        let url = Bundle.main.url(forResource: name, withExtension: "json", subdirectory: "api-stage2")!
        return try! Data(contentsOf: url)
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
