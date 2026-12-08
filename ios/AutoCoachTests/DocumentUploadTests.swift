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
                                           httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: reply.body)
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    override func stopLoading() { stopped.withLock { $0 = true } }
}

/// A synthetic SDK session in memory only. Never signs in or reads Keychain.
struct UploadSessionStorage: AuthLocalStorage {
    let data: Data
    func store(key: String, value: Data) throws {}
    func retrieve(key: String) throws -> Data? { data }
    func remove(key: String) throws {}
}

@MainActor
final class DocumentUploadTests: XCTestCase {
    nonisolated static let userID = "11111111-1111-1111-1111-111111111111"
    nonisolated static let documentID = "22222222-2222-2222-2222-222222222222"

    private var files: [URL] = []
    private var controllers: [DocumentUploadController] = []

    override func setUp() async throws {
        UploadURLProtocol.state.withLock { $0 = .init() }
    }

    override func tearDown() async throws {
        controllers.forEach { $0.cancelInFlight() }
        files.forEach { try? FileManager.default.removeItem(at: $0.deletingLastPathComponent()) }
    }

    func makeController(
        timing: DocumentUploadController.Timing = .init(pollInterval: .milliseconds(10),
                                                       processingTimeout: .seconds(2),
                                                       retryDelay: .milliseconds(10), registerRetryLimit: 2)
    ) throws -> DocumentUploadController {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadURLProtocol.self]
        let user = User(id: UUID(uuidString: Self.userID)!, appMetadata: [:],
                        userMetadata: [:], aud: "authenticated", createdAt: Date(), updatedAt: Date())
        let session = Session(accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
                              expiresAt: Date().timeIntervalSince1970 + 3600,
                              refreshToken: "fixture-refresh", user: user)
        let supabase = SupabaseClient(
            supabaseURL: URL(string: "https://storage.autocoach.test")!,
            supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session)),
                                      autoRefreshToken: false, emitLocalSessionAsInitialSession: true),
                           global: .init(session: URLSession(configuration: configuration)))
        )
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://backend.autocoach.test")!,
                            session: URLSession(configuration: configuration))
        let controller = DocumentUploadController(
            api: api, supabase: supabase,
            uploader: .init(baseURL: URL(string: "https://storage.autocoach.test")!,
                            apiKey: "fixture-publishable", configuration: configuration), timing: timing
        )
        controllers.append(controller)
        return controller
    }

    func file(_ name: String = "Study notes.pdf", data: Data = Data("%PDF-1.4 fixture".utf8)) throws -> URL {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(name)
        try data.write(to: url)
        files.append(url)
        return url
    }

    func wait(until condition: @escaping @MainActor () -> Bool, seconds: Double = 4) async throws {
        let deadline = ContinuousClock.now + .seconds(seconds)
        while !condition(), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertTrue(condition(), "Upload did not reach the expected state before the test deadline")
    }

    nonisolated static func document(status: String, filename: String = "Study notes.pdf") -> Data {
        try! JSONEncoder().encode(Document(id: documentID, filename: filename, file_type: "pdf",
                                          file_size: 16, status: status, ai_title: nil, session_id: nil,
                                          concept_count: nil, created_at: "2026-12-07T00:00:00Z"))
    }

    func testResetDoesNotPublishCancelledUploadFailure() async throws {
        UploadURLProtocol.state.withLock { state in
            state.respond = { _ in .init(delay: 0.5) }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait {
            controller.phase == .uploading && UploadURLProtocol.state.withLock { !$0.requests.isEmpty }
        }
        controller.resetToPicking()
        // Wait past the fixture's upload reply, so a late completion would try
        // to register if cancellation or the current-run guard regressed.
        try await Task.sleep(for: .milliseconds(600))
        XCTAssertEqual(controller.phase, .picking)
        XCTAssertNil(controller.failure)
        XCTAssertNil(controller.pickedFilename)
        XCTAssertFalse(UploadURLProtocol.state.withLock {
            $0.requests.contains { $0.url!.path == "/documents/register" }
        })
    }

    func testEveryFailureMessageMatchesItsRecoveryAction() {
        let failures: [UploadFailure] = [
            .oversized(bytes: 21 * 1024 * 1024), .documentQuota,
            .registerRejected(kind: .invalidType), .registerRejected(kind: .invalidPath),
            .registerRejected(kind: .mismatch), .registerRejected(kind: .notFoundInStorage),
            .registerRejected(kind: .other), .processingFailed, .processingTimedOut,
            .fileUnavailable, .interrupted, .generic
        ]
        for failure in failures {
            let copy = failure.message.lowercased()
            XCTAssertFalse(copy.contains("try again"), "\(failure): \(failure.message)")
            XCTAssertFalse(copy.contains("try uploading again"), "\(failure): \(failure.message)")
        }
        XCTAssertFalse(UploadFailure.interrupted.message.contains("not registered"),
                       "An interrupted register response cannot prove the server did not accept it")
    }

    func testPDFStoragePathAndRegisterThenReady() async throws {
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/register" {
                    return .init(body: Self.document(status: "pending"))
                }
                if request.httpMethod == "GET" {
                    return .init(body: Self.document(status: "ready"))
                }
                return .init()
            }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .ready || controller.phase == .failed }
        XCTAssertEqual(controller.phase, .ready, "\(String(describing: controller.failure))")
        XCTAssertEqual(controller.readyDocumentID, Self.documentID)
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.count, 3)
        let storage = try XCTUnwrap(requests.first)
        XCTAssertEqual(storage.httpMethod, "POST")
        XCTAssertEqual(storage.value(forHTTPHeaderField: "Content-Type"), "application/pdf")
        XCTAssertEqual(storage.value(forHTTPHeaderField: "Authorization"), "Bearer fixture-access")
        XCTAssertEqual(storage.value(forHTTPHeaderField: "x-upsert"), "false")
        let path = storage.url!.path.replacingOccurrences(of: "/storage/v1/object/documents/", with: "")
        let components = path.split(separator: "/")
        XCTAssertEqual(components.count, 3)
        XCTAssertEqual(components.first.map(String.init), Self.userID)
        XCTAssertNotNil(UUID(uuidString: String(components[1])))
        XCTAssertEqual(String(components[2]), "Study notes.pdf")
        let registration = try XCTUnwrap(requests.first { $0.url!.path == "/documents/register" })
        XCTAssertEqual(registration.httpMethod, "POST")
        XCTAssertEqual(registration.value(forHTTPHeaderField: "Authorization"), "Bearer fixture-access")
        let body = try JSONDecoder().decode(RegisterDocumentRequest.self, from: try XCTUnwrap(registration.httpBody))
        XCTAssertEqual(body.file_path, path)
        XCTAssertEqual(body.filename, "Study notes.pdf")
        XCTAssertEqual(body.file_type, "pdf")
        XCTAssertEqual(body.file_size, Data("%PDF-1.4 fixture".utf8).count)
        XCTAssertEqual(requests.last?.url?.path, "/documents/\(Self.documentID)")
    }

    func respondWithTerminalStatus(_ status: String, getDelay: TimeInterval = 0) {
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                switch request.url!.path {
                case "/documents/register": return .init(body: Self.document(status: "pending"))
                case "/documents/\(Self.documentID)":
                    return .init(body: Self.document(status: status), delay: getDelay)
                default: return .init()
                }
            }
        }
    }

    func testPPTXAndReservedFilenameStayInOneObjectComponent() async throws {
        respondWithTerminalStatus("ready")
        let controller = try makeController()
        let filename = "Week 2 ?#%+ slides.PPTX"
        controller.start(with: try file(filename))
        try await wait { controller.phase == .ready || controller.phase == .failed }
        XCTAssertEqual(controller.phase, .ready)
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        let storage = try XCTUnwrap(requests.first)
        XCTAssertEqual(storage.url?.lastPathComponent, "Week 2 -+ slides.PPTX")
        XCTAssertNil(storage.url?.query)
        XCTAssertNil(storage.url?.fragment)
        XCTAssertEqual(storage.value(forHTTPHeaderField: "Content-Type"),
                       "application/vnd.openxmlformats-officedocument.presentationml.presentation")
        let registration = try XCTUnwrap(requests.first { $0.url!.path == "/documents/register" })
        let body = try JSONDecoder().decode(RegisterDocumentRequest.self, from: try XCTUnwrap(registration.httpBody))
        XCTAssertEqual(body.file_type, "pptx")
        XCTAssertEqual(body.filename, filename)
        XCTAssertTrue(body.file_path.hasSuffix("/Week 2 -+ slides.PPTX"))
    }

    func testStorageSafeFilenamesKeepOriginalRegistrationNames() async throws {
        // Same vectors as the web upload-hook test. Expected values are literals.
        let cases = [
            ("Résumé – Week 2 [final] #3.pdf", "Resume - Week 2 -final- -3.pdf"),
            ("Re\u{301}sume\u{301}.pdf", "Resume.pdf"),
            ("Coach’s notes.pdf", "Coach-s notes.pdf"),
            ("Week 2 ?#%+ slides.PPTX", "Week 2 -+ slides.PPTX"),
            ("query?notes.pdf", "query-notes.pdf"),
            ("fragment#notes.pdf", "fragment-notes.pdf"),
            ("percent%20notes.pdf", "percent-20notes.pdf"),
            ("folder\\notes.pdf", "folder-notes.pdf"),
            (".pdf", "document.pdf"),
            ("....pdf", "document.pdf"),
            ("你好.pdf", "document.pdf")
        ]
        var paths: Set<String> = []
        for (filename, slug) in cases + [cases[0]] {
            UploadURLProtocol.state.withLock { state in
                state.requests = []
                state.respond = { request in
                    if request.url!.path.hasPrefix("/storage/") {
                        let valid = request.url!.lastPathComponent.range(
                            of: #"^[A-Za-z0-9!.*'() &$=@;:+,?-]+$"#, options: .regularExpression
                        ) != nil
                        return .init(status: valid ? 200 : 400)
                    }
                    return .init(body: Self.document(status: "ready", filename: filename))
                }
            }
            let controller = try makeController()
            controller.start(with: try file(filename))
            try await wait { controller.phase == .ready || controller.phase == .failed }
            XCTAssertEqual(controller.phase, .ready, filename)
            let requests = UploadURLProtocol.state.withLock { $0.requests }
            let storage = try XCTUnwrap(requests.first { $0.url!.path.hasPrefix("/storage/") }, filename)
            XCTAssertEqual(storage.url?.lastPathComponent, slug, filename)
            XCTAssertNil(storage.url?.query)
            XCTAssertNil(storage.url?.fragment)
            let registration = try XCTUnwrap(requests.first { $0.url!.path == "/documents/register" }, filename)
            let body = try JSONDecoder().decode(RegisterDocumentRequest.self, from: try XCTUnwrap(registration.httpBody))
            XCTAssertEqual(body.filename, filename)
            XCTAssertEqual(storage.url?.path, "/storage/v1/object/documents/\(body.file_path)", filename)
            XCTAssertTrue(body.file_path.hasSuffix("/\(slug)"))
            XCTAssertTrue(paths.insert(body.file_path).inserted, "Every upload must retain a unique UUID")
        }
    }

    func testUnsupportedTypeNeverUploadsAndExplainsAllowedTypes() async throws {
        let controller = try makeController()
        controller.start(with: try file("notes.docx"))
        try await wait { controller.phase == .failed }
        XCTAssertEqual(controller.failure, .registerRejected(kind: .invalidType))
        XCTAssertTrue(controller.failure!.message.contains("PDF or PPTX"))
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
    }

    func testOversizedFileNeverUploads() async throws {
        let controller = try makeController()
        let size = 20 * 1024 * 1024 + 1
        controller.start(with: try file(data: Data(repeating: 0, count: size)))
        try await wait { controller.phase == .failed }
        XCTAssertEqual(controller.failure, .oversized(bytes: size))
        XCTAssertEqual(controller.oversizedDisplayBytes, size)
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
    }

    func testProcessingFailedNeverBecomesReady() async throws {
        respondWithTerminalStatus("failed")
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .failed }
        XCTAssertEqual(controller.failure, .processingFailed)
        XCTAssertNil(controller.readyDocumentID)
    }

    func testPendingAndProcessingArePolledUntilReady() async throws {
        let polls = OSAllocatedUnfairLock(initialState: 0)
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.httpMethod == "GET" {
                    let count = polls.withLock { $0 += 1; return $0 }
                    return .init(body: Self.document(status: count == 1 ? "pending" : count == 2 ? "processing" : "ready"))
                }
                return .init(body: Self.document(status: "pending"))
            }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .ready }
        XCTAssertEqual(polls.withLock { $0 }, 3)
    }

    func testProcessingTimeoutAndRetryUseSameRegisteredDocument() async throws {
        respondWithTerminalStatus("processing")
        let controller = try makeController(timing: .init(pollInterval: .milliseconds(10),
                                                          processingTimeout: .milliseconds(150)))
        controller.start(with: try file())
        try await wait { controller.phase == .failed }
        XCTAssertEqual(controller.failure, .processingTimedOut)
        XCTAssertTrue(controller.failure!.message.contains("Library"))
        respondWithTerminalStatus("ready")
        controller.retry()
        try await wait { controller.phase == .ready }
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.filter { $0.httpMethod == "POST" }.count, 2,
                       "Retry must not upload or register another document")
        XCTAssertEqual(controller.readyDocumentID, Self.documentID)
    }

    func testProcessingDeadlineCancelsStalledGET() async throws {
        respondWithTerminalStatus("ready", getDelay: 5)
        let controller = try makeController(timing: .init(processingTimeout: .milliseconds(150)))
        controller.start(with: try file())
        try await wait(until: { controller.phase == .failed }, seconds: 1)
        XCTAssertEqual(controller.failure, .processingTimedOut)
    }

    func testTransientPollingErrorsRetryWithinDeadline() async throws {
        let polls = OSAllocatedUnfairLock(initialState: 0)
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.httpMethod == "GET" {
                    let count = polls.withLock { $0 += 1; return $0 }
                    if count <= 2 {
                        return .init(status: count == 1 ? 503 : 429,
                                     body: Data(#"{"detail":"Slow down"}"#.utf8))
                    }
                    return .init(body: Self.document(status: "ready"))
                }
                return .init(body: Self.document(status: "pending"))
            }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .ready }
        XCTAssertEqual(polls.withLock { $0 }, 3)
    }

    func testRegisterRateLimitRetriesAreBounded() async throws {
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                request.url!.path == "/documents/register"
                    ? .init(status: 429, body: Data(#"{"detail":"Slow down"}"#.utf8)) : .init()
            }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .failed }
        XCTAssertEqual(controller.failure, .generic)
        XCTAssertEqual(UploadURLProtocol.state.withLock {
            $0.requests.filter { $0.url!.path == "/documents/register" }.count
        }, 3)
    }

    func testRegisterQuotaShowsDesignedFailureAndFetchesDocumentList() async throws {
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/register" {
                    return .init(status: 429, body: Data(#"{"detail":"Document limit reached (2). Please delete a document."}"#.utf8))
                }
                if request.httpMethod == "GET" {
                    return .init(body: Data(#"{"documents":[]}"#.utf8))
                }
                return .init()
            }
        }
        let controller = try makeController()
        controller.start(with: try file())
        try await wait {
            UploadURLProtocol.state.withLock {
                $0.requests.contains { $0.url!.absoluteString == "https://backend.autocoach.test/documents/" }
            }
        }
        XCTAssertEqual(controller.failure, .documentQuota)
        XCTAssertEqual(UploadURLProtocol.state.withLock {
            $0.requests.filter { $0.url!.path == "/documents/register" }.count
        }, 1)
    }

    func testRawStorageAndRegisterPayloadsNeverReachFailureCopy() async throws {
        for endpoint in ["storage", "register"] {
            UploadURLProtocol.state.withLock { state in
                state.requests = []
                state.respond = { request in
                    let reject = endpoint == "storage" || request.url!.path == "/documents/register"
                    return reject ? .init(status: 500, body: Data(#"{"detail":"private internal diagnostic"}"#.utf8)) : .init()
                }
            }
            let controller = try makeController()
            controller.start(with: try file())
            try await wait { controller.phase == .failed }
            XCTAssertEqual(controller.failure, .generic)
            XCTAssertFalse(controller.failure!.message.contains("diagnostic"))
            let requests = UploadURLProtocol.state.withLock { $0.requests }
            XCTAssertEqual(requests.count, endpoint == "storage" ? 1 : 2)
        }
    }

    func testReplacementUploadCannotInheritOldFailure() async throws {
        respondWithTerminalStatus("ready", getDelay: 0.3)
        let controller = try makeController()
        controller.start(with: try file())
        try await wait { controller.phase == .processing }
        controller.start(with: try file("second.pdf"))
        try await wait { controller.phase == .ready }
        XCTAssertNil(controller.failure)
        XCTAssertEqual(controller.pickedFilename, "second.pdf")
    }
}
