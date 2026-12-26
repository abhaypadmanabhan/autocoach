import Foundation
import os
import Supabase
import XCTest
@testable import AutoCoach

/// Every HTTP(S) request is intercepted, including unexpected auth requests.
/// No fixture can fall through to a real backend or credential store.
/// URLProtocol inherits unchecked sendability; mutable cross-thread state is locked.
final class UploadURLProtocol: URLProtocol, @unchecked Sendable {
    struct Reply: Sendable {
        var status = 200
        var body = Data("{}".utf8)
        var delay: TimeInterval = 0
        var headers: [String: String] = [:]
    }

    struct State {
        var requests: [URLRequest] = []
        var respond: @Sendable (URLRequest) -> Reply = { _ in Reply(status: 500) }
    }

    static let state = OSAllocatedUnfairLock(initialState: State())
    private let stopped = OSAllocatedUnfairLock(initialState: false)

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        var captured = request
        if captured.httpBody == nil, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var body = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                guard count > 0 else { break }
                body.append(buffer, count: count)
            }
            captured.httpBody = body
        }
        let recorded = captured
        let reply = Self.state.withLock { state in
            state.requests.append(recorded)
            return state.respond(recorded)
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay) { [self] in
            guard !stopped.withLock({ $0 }) else { return }
            let response = HTTPURLResponse(url: request.url!, statusCode: reply.status,
                                           httpVersion: nil, headerFields: reply.headers)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: reply.body)
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    override func stopLoading() { stopped.withLock { $0 = true } }
}

/// A synthetic SDK session in memory only. Never signs in or reads Keychain.
final class UploadSessionStorage: AuthLocalStorage, Sendable {
    private let value: OSAllocatedUnfairLock<[String: Data]>
    init(data: Data) { value = OSAllocatedUnfairLock(initialState: ["fixture-session": data]) }
    func store(key: String, value: Data) throws { self.value.withLock { $0[key] = value } }
    func retrieve(key: String) throws -> Data? { value.withLock { $0[key] } }
    func remove(key: String) throws { value.withLock { _ = $0.removeValue(forKey: key) } }
}


@MainActor
enum TestNetwork {
    static let userID = "11111111-1111-1111-1111-111111111111"
    static let documentID = "22222222-2222-2222-2222-222222222222"

    static func clients(metadata: [String: AnyJSON] = [:], apple: Bool = false) throws -> (SupabaseClient, APIClient, URLSessionConfiguration) {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadURLProtocol.self]
        let user = User(id: UUID(uuidString: userID)!, appMetadata: apple ? ["provider": .string("apple")] : [:],
                        userMetadata: metadata, aud: "authenticated", createdAt: Date(), updatedAt: Date())
        let session = Session(accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
                              expiresAt: Date().timeIntervalSince1970 + 3600,
                              refreshToken: "fixture-refresh", user: user)
        let supabase = SupabaseClient(
            supabaseURL: URL(string: "https://storage.autocoach.test")!, supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session)), storageKey: "fixture-session",
                                      autoRefreshToken: false, emitLocalSessionAsInitialSession: true),
                           global: .init(session: URLSession(configuration: configuration)))
        )
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://backend.autocoach.test")!,
                            session: URLSession(configuration: configuration))
        return (supabase, api, configuration)
    }

    nonisolated static func document(status: String, filename: String = "Study notes.pdf") -> Data {
        try! JSONEncoder().encode(Document(id: "22222222-2222-2222-2222-222222222222", filename: filename, file_type: "pdf",
                                          file_size: 16, status: status, ai_title: nil, session_id: nil,
                                          concept_count: nil, created_at: "2026-12-07T00:00:00Z"))
    }

    static func consent(accepted: Bool = true) -> UploadConsent {
        let defaults = UserDefaults(suiteName: "stage2-test-\(UUID())")!
        let consent = UploadConsent(defaults: defaults)
        if accepted { consent.agree(for: TestNetwork.userID) }
        return consent
    }

    static func wait(until condition: @escaping @MainActor () -> Bool, seconds: Double = 4) async throws {
        let deadline = ContinuousClock.now + .seconds(seconds)
        while !condition(), ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(condition(), "State did not reach the expectation before the deadline")
    }
}

@MainActor
final class DocumentUploadTests: XCTestCase {
    private var files: [URL] = []
    private var controllers: [DocumentUploadController] = []

    override func setUp() async throws { UploadURLProtocol.state.withLock { $0 = .init() } }
    override func tearDown() async throws {
        controllers.forEach { $0.cancelInFlight() }
        files.forEach { try? FileManager.default.removeItem(at: $0.deletingLastPathComponent()) }
    }

    private func controller(consent: UploadConsent? = nil, timing: DocumentUploadController.Timing = .init(
        pollInterval: .milliseconds(10), processingTimeout: .seconds(2), retryDelay: .milliseconds(10)
    )) throws -> DocumentUploadController {
        let (supabase, api, configuration) = try TestNetwork.clients()
        let controller = DocumentUploadController(api: api, supabase: supabase, consent: consent ?? TestNetwork.consent(),
                                                  uploader: .init(configuration: configuration), timing: timing)
        controllers.append(controller)
        return controller
    }

    private func file(_ name: String = "Study notes.pdf", data: Data = Data("%PDF-1.4 fixture".utf8)) throws -> URL {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(name)
        try data.write(to: url)
        files.append(url)
        return url
    }

    private func respond(status: String = "ready", delay: TimeInterval = 0) throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                switch request.url!.path {
                case "/documents/upload-url": return .init(body: grant)
                case "/documents/register": return .init(body: TestNetwork.document(status: "pending"))
                case "/documents/22222222-2222-2222-2222-222222222222":
                    return .init(body: TestNetwork.document(status: status), delay: delay)
                default: return .init()
                }
            }
        }
    }

    func testSignedUploadOrderHeadersAndRegistration() async throws {
        try respond()
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .ready || model.phase == .failed }
        XCTAssertEqual(model.phase, .ready, "\(String(describing: model.failure))")
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        guard requests.count == 4 else { return XCTFail("Expected grant, PUT, register and poll; got \(requests)") }
        XCTAssertEqual(requests.map { $0.httpMethod }, ["POST", "PUT", "POST", "GET"])
        XCTAssertEqual(requests[0].url?.path, "/documents/upload-url")
        let ask = try JSONDecoder().decode(UploadURLRequest.self, from: XCTUnwrap(requests[0].httpBody))
        XCTAssertEqual(ask.filename, "Study notes.pdf")
        XCTAssertEqual(ask.file_type, "pdf")
        XCTAssertEqual(ask.file_size, Data("%PDF-1.4 fixture".utf8).count)
        XCTAssertTrue(ask.consent)
        let grant = try JSONDecoder().decode(UploadGrant.self, from: Stage2ContractTests.fixture("upload-url.response"))
        XCTAssertEqual(requests[1].url, grant.signed_url)
        for (header, value) in grant.headers { XCTAssertEqual(requests[1].value(forHTTPHeaderField: header), value) }
        XCTAssertNil(requests[1].value(forHTTPHeaderField: "Authorization"), "Do not leak the app's bearer to a signed host")
        XCTAssertNil(requests[1].value(forHTTPHeaderField: "apikey"))
        XCTAssertEqual(requests[2].url?.path, "/documents/register")
        let body = try JSONDecoder().decode(RegisterDocumentRequest.self, from: XCTUnwrap(requests[2].httpBody))
        XCTAssertEqual(body.upload_id, grant.upload_id)
        XCTAssertEqual(body.file_path, grant.file_path)
        XCTAssertEqual(body.filename, ask.filename)
        XCTAssertEqual(body.file_size, ask.file_size)
        XCTAssertFalse(requests.contains { $0.url!.path.hasPrefix("/storage/v1/object/documents/") })
    }

    func testFailedPUTNeverRegistersOrResends() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { $0.url!.path == "/documents/upload-url" ? .init(body: grant) : .init(status: 500, body: Data(#"{"detail":"private internal diagnostic"}"#.utf8)) }
        }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .generic)
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.map { $0.httpMethod } }, ["POST", "PUT"])
    }

    func testCancelDuringPUTNeverRegistersAndIgnoresLateCompletion() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { $0.httpMethod == "PUT" ? .init(delay: 0.3) : .init(body: grant) }
        }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { UploadURLProtocol.state.withLock { $0.requests.contains { $0.httpMethod == "PUT" } } }
        model.resetToPicking()
        try await Task.sleep(for: .milliseconds(400))
        XCTAssertEqual(model.phase, .picking)
        XCTAssertNil(model.failure)
        XCTAssertNil(model.pickedFilename)
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.count }, 2)
    }

    func testConsentBlocksAllRequestsAndIsRemembered() async throws {
        let consent = TestNetwork.consent(accepted: false)
        let model = try controller(consent: consent)
        XCTAssertEqual(model.phase, .consent)
        model.start(with: try file())
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
        model.agreeToUpload()
        XCTAssertTrue(consent.accepted(for: TestNetwork.userID))
        XCTAssertEqual(try controller(consent: consent).phase, .picking)
        try respond()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .ready }
    }

    func testConsentRequiredReturnsToConsentBeforePUT() async throws {
        let refusal = try JSONDecoder().decode(ErrorFixture.self, from: Stage2ContractTests.fixture("error.consent-required"))
        let body = try JSONEncoder().encode(refusal.body)
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: 403, body: body) } }
        let consent = TestNetwork.consent()
        let model = try controller(consent: consent)
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .consent }
        XCTAssertFalse(consent.accepted(for: TestNetwork.userID))
        XCTAssertTrue(model.failure!.message.contains("They may not train on it"))
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.count }, 1)
        model.agreeToUpload()
        try respond()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .ready }
    }

    func testOriginalFilenamesAndPPTXTypeReachBackendUnchanged() async throws {
        struct Vector: Decodable { let filename: String; let slug: String }
        let vectors = try JSONDecoder().decode([Vector].self, from: Stage2ContractTests.fixture("upload-filenames"))
        for name in vectors.map(\.filename).filter({ !$0.contains("/") }) + ["Week 2 ?#%+ slides.PPTX"] {
            try respond()
            UploadURLProtocol.state.withLock { $0.requests = [] }
            let model = try controller()
            model.start(with: try file(name))
            try await TestNetwork.wait { model.phase == .ready || model.phase == .failed }
            XCTAssertEqual(model.phase, .ready, name)
            let requests = UploadURLProtocol.state.withLock { $0.requests }
            guard requests.count == 4 else { XCTFail("Expected four requests for \(name), got \(requests.count)"); continue }
            let ask = try JSONDecoder().decode(UploadURLRequest.self, from: XCTUnwrap(requests[0].httpBody))
            let body = try JSONDecoder().decode(RegisterDocumentRequest.self, from: XCTUnwrap(requests[2].httpBody))
            XCTAssertEqual(ask.filename, name)
            XCTAssertEqual(body.filename, name)
            XCTAssertEqual(body.file_type, name.hasSuffix("PPTX") ? "pptx" : "pdf")
            XCTAssertEqual(body.file_path, "11111111-1111-4111-8111-111111111111/44444444-4444-4444-8444-444444444444/lecture-3-cells.pdf", "The backend owns the storage path")
        }
    }

    func testUnsupportedTypeAndOversizedFileNeverRequestGrant() async throws {
        let model = try controller()
        model.start(with: try file("notes.docx"))
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .registerRejected(kind: .invalidType))
        let size = 20 * 1024 * 1024 + 1
        model.start(with: try file(data: Data(repeating: 0, count: size)))
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .oversized(bytes: size))
        XCTAssertEqual(model.oversizedDisplayBytes, size)
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
    }

    func testProcessingFailedNeverBecomesReady() async throws {
        try respond(status: "failed")
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .processingFailed)
        XCTAssertNil(model.readyDocumentID)
    }

    func testPendingAndProcessingArePolledUntilReady() async throws {
        let polls = OSAllocatedUnfairLock(initialState: 0)
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                if request.httpMethod == "GET" {
                    let count = polls.withLock { $0 += 1; return $0 }
                    return .init(body: TestNetwork.document(status: count == 1 ? "pending" : count == 2 ? "processing" : "ready"))
                }
                return .init(body: TestNetwork.document(status: "pending"))
            }
        }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .ready }
        XCTAssertEqual(polls.withLock { $0 }, 3)
    }

    func testTimeoutAndCheckStatusKeepSameRegisteredDocument() async throws {
        try respond(status: "processing")
        let model = try controller(timing: .init(pollInterval: .milliseconds(10), processingTimeout: .milliseconds(100)))
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .processingTimedOut)
        try respond()
        model.retry()
        try await TestNetwork.wait { model.phase == .ready }
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.filter { $0.httpMethod != "GET" }.count }, 3)
    }

    func testDeadlineCancelsStalledGET() async throws {
        try respond(delay: 5)
        let model = try controller(timing: .init(processingTimeout: .milliseconds(100)))
        model.start(with: try file())
        try await TestNetwork.wait(until: { model.phase == .failed }, seconds: 1)
        XCTAssertEqual(model.failure, .processingTimedOut)
    }

    func testTransientPollingErrorsRetryWithinDeadline() async throws {
        let polls = OSAllocatedUnfairLock(initialState: 0)
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                if request.httpMethod == "GET" {
                    let count = polls.withLock { $0 += 1; return $0 }
                    if count <= 2 { return .init(status: count == 1 ? 503 : 429, body: Data(#"{"detail":"Slow down"}"#.utf8)) }
                    return .init(body: TestNetwork.document(status: "ready"))
                }
                return .init(body: TestNetwork.document(status: "pending"))
            }
        }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .ready }
        XCTAssertEqual(polls.withLock { $0 }, 3)
    }

    func testRegisterMinuteRefusalStopsAfterThreeTries() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                return request.url!.path == "/documents/register"
                    ? .init(status: 429, body: Data(#"{"detail":"Rate limit exceeded. Please slow down and try again."}"#.utf8)) : .init()
            }
        }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure?.message, "Rate limit exceeded. Please slow down and try again.")
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/documents/register" }.count }, 3)
    }

    func testDocumentLimitPausesBeforePUTWithoutDeletionAdvice() async throws {
        let example = try JSONDecoder().decode(ErrorFixture.self, from: Stage2ContractTests.fixture("error.document-limit"))
        let data = try JSONEncoder().encode(example.body)
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: 429, body: data) } }
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(model.failure, .documentQuota)
        XCTAssertFalse(model.failure!.message.contains("Delete"))
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.count }, 1)
    }

    func testRegister400sKeepTheirDesignedRecoveryAndRaw500StaysPrivate() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        let cases: [(Int, String, UploadFailure)] = [
            (400, "Invalid file path", .registerRejected(kind: .invalidPath)),
            (400, "File type mismatch", .registerRejected(kind: .mismatch)),
            (400, "File not found in storage", .registerRejected(kind: .notFoundInStorage)),
            (400, "Registration rejected", .registerRejected(kind: .other)),
            (500, "private internal diagnostic", .registrationUncertain)
        ]
        for (status, detail, expected) in cases {
            let body = try JSONEncoder().encode(["detail": detail])
            UploadURLProtocol.state.withLock { state in
                state.respond = { request in
                    if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                    return request.url!.path == "/documents/register" ? .init(status: status, body: body) : .init()
                }
            }
            let model = try controller()
            model.start(with: try file())
            try await TestNetwork.wait { model.phase == .failed }
            XCTAssertEqual(model.failure, expected)
            XCTAssertFalse(model.failure!.message.contains("diagnostic"))
        }
    }

    func testEveryLocalFailureMessageMatchesItsRecoveryAction() {
        let failures: [UploadFailure] = [
            .oversized(bytes: 21 * 1024 * 1024), .documentQuota,
            .registerRejected(kind: .invalidType), .registerRejected(kind: .invalidPath),
            .registerRejected(kind: .mismatch), .registerRejected(kind: .notFoundInStorage),
            .registerRejected(kind: .other), .processingFailed, .processingTimedOut,
            .fileUnavailable, .interrupted, .generic
        ]
        // Server refusals use the sentences in the shared examples, checked separately.
        for failure in failures {
            XCTAssertFalse(failure.message.lowercased().contains("try again"))
            XCTAssertFalse(failure.message.lowercased().contains("try uploading again"))
        }
        XCTAssertFalse(UploadFailure.interrupted.message.contains("not registered"))
    }

    func testReplacementCannotInheritOldFailure() async throws {
        try respond(delay: 0.2)
        let model = try controller()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .processing }
        model.start(with: try file("second.pdf"))
        try await TestNetwork.wait { model.phase == .ready }
        XCTAssertNil(model.failure)
        XCTAssertEqual(model.pickedFilename, "second.pdf")
    }
}
