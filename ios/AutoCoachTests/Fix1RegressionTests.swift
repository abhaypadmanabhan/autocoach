import Foundation
import os
import Supabase
import SwiftUI
import UIKit
import XCTest
@testable import AutoCoach

/// Independent scaffolding lets this whole file run on the pre-fix app.
final class Fix1URLProtocol: URLProtocol, @unchecked Sendable {
    struct Reply: Sendable {
        var status = 200
        var body = Data("{}".utf8)
        var delay: TimeInterval = 0
        var error: URLError.Code?
        var headers: [String: String] = [:]
        var beforeDelivery: (@Sendable () -> Void)?
    }
    struct State {
        var requests: [URLRequest] = []
        var respond: @Sendable (URLRequest) -> Reply = { _ in .init(status: 500) }
    }
    static let state = OSAllocatedUnfairLock(initialState: State())
    private let stopped = OSAllocatedUnfairLock(initialState: false)
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        var captured = request
        if captured.httpBody == nil, let stream = captured.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var data = Data()
            var bytes = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&bytes, maxLength: bytes.count)
                guard n > 0 else { break }
                data.append(bytes, count: n)
            }
            captured.httpBody = data
        }
        let recorded = captured
        let reply = Self.state.withLock { state in
            state.requests.append(recorded)
            return state.respond(recorded)
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay) { [self] in
            reply.beforeDelivery?()
            guard !stopped.withLock({ $0 }) else { return }
            if let error = reply.error { client?.urlProtocol(self, didFailWithError: URLError(error)); return }
            client?.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: reply.status,
                                                                httpVersion: nil, headerFields: reply.headers)!, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: reply.body)
            client?.urlProtocolDidFinishLoading(self)
        }
    }
    override func stopLoading() { stopped.withLock { $0 = true } }
}

private final class Fix1SessionStorage: AuthLocalStorage, Sendable {
    private let values: OSAllocatedUnfairLock<[String: Data]>
    init(_ data: Data?) { values = .init(initialState: data.map { ["fix1-session": $0] } ?? [:]) }
    func store(key: String, value: Data) throws { values.withLock { $0[key] = value } }
    func retrieve(key: String) throws -> Data? { values.withLock { $0[key] } }
    func remove(key: String) throws { values.withLock { _ = $0.removeValue(forKey: key) } }
}

@MainActor @Observable
private final class ExportRedrawState { var revision = 0 }

/// Uses the same @State initializer as SettingsView, under an observed parent.
private struct ExportSettingsValue: View {
    @State private var account: AccountDataController
    let revision: Int
    init(auth: AuthStore, api: APIClient, revision: Int, created: (AccountDataController) -> Void) {
        let account = AccountDataController(api: api, auth: auth)
        _account = State(initialValue: account)
        self.revision = revision
        created(account)
    }
    var body: some View { Text("Settings \(revision)") }
}

private struct ExportRedrawParent: View {
    let state: ExportRedrawState
    let auth: AuthStore
    let api: APIClient
    let created: (AccountDataController) -> Void
    var body: some View {
        ExportSettingsValue(auth: auth, api: api, revision: state.revision, created: created)
    }
}

@MainActor
final class Fix1RegressionTests: XCTestCase {
    static let accountA = "aaaaaaaa-1111-4111-8111-111111111111"
    static let accountB = "bbbbbbbb-2222-4222-8222-222222222222"
    private let unknown = "We got no answer, so we can't tell whether your account was deleted."
    private var controllers: [DocumentUploadController] = []
    private var folders: [URL] = []

    override func setUp() async throws { Fix1URLProtocol.state.withLock { $0 = .init() } }
    override func tearDown() async throws {
        controllers.forEach { $0.cancelInFlight() }
        folders.forEach { try? FileManager.default.removeItem(at: $0) }
    }

    private func session(_ id: String) -> Session {
        let now = Date()
        let user = User(id: UUID(uuidString: id)!, appMetadata: [:], userMetadata: [:], aud: "authenticated",
                        email: "student@example.com", createdAt: now, updatedAt: now)
        return Session(accessToken: "fixture-\(id)", tokenType: "bearer", expiresIn: 3600,
                       expiresAt: now.timeIntervalSince1970 + 3600, refreshToken: "fixture-refresh", user: user)
    }
    private func clients(_ id: String? = accountA) throws -> (SupabaseClient, APIClient, URLSessionConfiguration) {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Fix1URLProtocol.self]
        let data = try id.map { try JSONEncoder().encode(session($0)) }
        let supabase = SupabaseClient(supabaseURL: URL(string: "https://fix1.invalid")!, supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: Fix1SessionStorage(data), storageKey: "fix1-session", autoRefreshToken: false,
                                      emitLocalSessionAsInitialSession: true), global: .init(session: URLSession(configuration: config))))
        return (supabase, APIClient(supabase: supabase, baseURL: URL(string: "https://fix1.invalid")!, session: URLSession(configuration: config)), config)
    }
    private func controller(_ id: String?, consent: UploadConsent) throws -> DocumentUploadController {
        let (supabase, api, config) = try clients(id)
        let controller = DocumentUploadController(api: api, supabase: supabase, consent: consent,
            uploader: .init(configuration: config), timing: .init(pollInterval: .milliseconds(10), processingTimeout: .seconds(2), retryDelay: .milliseconds(10)))
        controllers.append(controller)
        return controller
    }
    private func accountModel() async throws -> (AccountDataController, AuthStore, SupabaseClient) {
        let (supabase, api, _) = try clients()
        let defaults = UserDefaults(suiteName: "fix1-account-\(UUID())")!
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        folders.append(folder)
        let local = AccountLocalData(store: .init(directory: folder), balances: defaults, preferences: defaults,
                                     consent: .init(defaults: defaults), cancelReminders: {})
        let auth = AuthStore(supabase: supabase, localData: local)
        try await TestNetwork.wait { auth.state == .signedIn }
        return (AccountDataController(api: api, auth: auth), auth, supabase)
    }
    private func file() throws -> URL {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        folders.append(directory)
        let file = directory.appendingPathComponent("study.pdf")
        try Data("%PDF-1.4 fixture".utf8).write(to: file)
        return file
    }

    func testOneAccountsConsentNeverAuthorisesAnotherAccount() async throws {
        let defaults = UserDefaults(suiteName: "fix1-consent-\(UUID())")!
        let consent = UploadConsent(defaults: defaults)
        let a = try controller(Self.accountA, consent: consent)
        XCTAssertEqual(a.phase, .consent)
        a.agreeToUpload()
        XCTAssertEqual(a.phase, .picking)
        let b = try controller(Self.accountB, consent: consent)
        XCTAssertEqual(b.phase, .consent)
        b.start(with: try file())
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(Fix1URLProtocol.state.withLock { $0.requests.isEmpty }, "B must not send consent=true for A's agreement")
        XCTAssertEqual(b.phase, .consent)
        XCTAssertEqual(try controller(Self.accountA, consent: consent).phase, .picking)
    }

    func testOldDeviceWideConsentDoesNotAuthoriseAnyAccount() throws {
        let defaults = UserDefaults(suiteName: "fix1-legacy-\(UUID())")!
        defaults.set(true, forKey: "aiUploadConsent")
        XCTAssertEqual(try controller(Self.accountA, consent: UploadConsent(defaults: defaults)).phase, .consent)
    }

    func testNoSignedInUserCannotRecordConsentOrUpload() async throws {
        let consent = UploadConsent(defaults: UserDefaults(suiteName: "fix1-no-user-\(UUID())")!)
        let model = try controller(nil, consent: consent)
        model.agreeToUpload()
        XCTAssertEqual(model.phase, .consent)
        model.start(with: try file())
        try await Task.sleep(for: .milliseconds(30))
        XCTAssertTrue(Fix1URLProtocol.state.withLock { $0.requests.isEmpty })
    }

    func testDeletionNoAnswerAndGatewayFailuresKeepSessionWithoutClaimingRemoval() async throws {
        let replies: [Fix1URLProtocol.Reply] = [.init(status: 502), .init(status: 504), .init(error: .networkConnectionLost), .init(error: .timedOut)]
        for reply in replies {
            Fix1URLProtocol.state.withLock { state in state = .init(); state.respond = { _ in reply } }
            let (model, auth, supabase) = try await accountModel()
            model.confirmation = "DELETE"
            await model.deleteAccount()
            XCTAssertEqual(model.errorMessage, unknown)
            XCTAssertEqual(auth.state, .signedIn)
            XCTAssertNotNil(supabase.auth.currentSession)
            XCTAssertEqual(Fix1URLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/me" }.count }, 1)
        }
    }


    func testAccountDeletionGetsThirtySecondRequestTimeout() async throws {
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(status: 500) } }
        let (model, _, _) = try await accountModel()
        model.confirmation = "DELETE"
        await model.deleteAccount()
        let request = try XCTUnwrap(Fix1URLProtocol.state.withLock { $0.requests.first })
        XCTAssertEqual(request.timeoutInterval, 30)
    }

    func testSlowSignOutCannotOverwriteTheNextAccountsState() async throws { try await delayedLogout(deleted: false) }
    private func delayedLogout(deleted: Bool) async throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let responseB = try encoder.encode(session(Self.accountB))
        Fix1URLProtocol.state.withLock { state in
            state.respond = { request in
                request.url!.path == "/auth/v1/logout" ? .init(delay: 0.3) : .init(body: responseB)
            }
        }
        let (_, auth, supabase) = try await accountModel()
        let logout = Task { if deleted { await auth.accountDeleted(notice: "Deleted") } else { await auth.signOut() } }
        try await TestNetwork.wait { Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/auth/v1/logout" } } }
        await auth.signIn(email: "student@example.com", password: "password123")
        XCTAssertEqual(supabase.auth.currentUser?.id.uuidString.lowercased(), Self.accountB)
        await logout.value
        XCTAssertEqual(auth.state, .signedIn)
        XCTAssertEqual(supabase.auth.currentUser?.id.uuidString.lowercased(), Self.accountB)
    }

    func testRegisterRetriesOnlyRateLimitThreeTimesWithTheSameGrant() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        let attempts = OSAllocatedUnfairLock(initialState: 0)
        Fix1URLProtocol.state.withLock { state in
            state.respond = { request in
                if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                if request.url!.path == "/documents/register" {
                    let n = attempts.withLock { $0 += 1; return $0 }
                    return n < 3 ? .init(status: 429, body: Data(#"{"detail":"Rate limit exceeded. Please slow down and try again."}"#.utf8)) : .init(body: TestNetwork.document(status: "pending"))
                }
                return request.httpMethod == "GET" ? .init(body: TestNetwork.document(status: "ready")) : .init()
            }
        }
        let model = try controller(Self.accountA, consent: UploadConsent(defaults: UserDefaults(suiteName: "fix1-rate-\(UUID())")!))
        model.agreeToUpload()
        model.start(with: try file())
        try await TestNetwork.wait { model.phase == .failed || model.phase == .ready }
        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(attempts.withLock { $0 }, 3)
        let requests = Fix1URLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/documents/register" } }
        let bodies = try requests.map { try JSONDecoder().decode(RegisterDocumentRequest.self, from: XCTUnwrap($0.httpBody)) }
        XCTAssertEqual(Set(bodies.map(\.upload_id)), ["44444444-4444-4444-8444-444444444444"])
    }

    func testLostRegisterAnswerAnd500NeverResendAndPointToLibrary() async throws {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        for reply: Fix1URLProtocol.Reply in [.init(status: 500), .init(error: .networkConnectionLost)] {
            Fix1URLProtocol.state.withLock { state in
                state = .init()
                state.respond = { request in
                    if request.url!.path == "/documents/upload-url" { return .init(body: grant) }
                    return request.url!.path == "/documents/register" ? reply : .init()
                }
            }
            let model = try controller(Self.accountA, consent: UploadConsent(defaults: UserDefaults(suiteName: "fix1-register-\(UUID())")!))
            model.agreeToUpload()
            model.start(with: try file())
            try await TestNetwork.wait { model.phase == .failed }
            XCTAssertTrue(model.failure?.message.contains("Library") == true)
            XCTAssertFalse(model.failure?.message.contains("Choose a file") == true)
            XCTAssertEqual(Fix1URLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/documents/register" }.count }, 1)
        }
    }


    func testParentRedrawCreatingANewControllerKeepsTheSharedExport() async throws {
        let data = try Stage2ContractTests.fixture("me-export.response")
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(body: data) } }
        let (supabase, api, _) = try clients()
        let auth = AuthStore(supabase: supabase)
        let state = ExportRedrawState()
        var shown: AccountDataController?
        var creations = 0
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 300, height: 400))
        window.rootViewController = UIHostingController(rootView: ExportRedrawParent(state: state, auth: auth, api: api) {
            if shown == nil { shown = $0 }
            creations += 1
        })
        window.isHidden = false
        defer { window.isHidden = true }
        try await TestNetwork.wait { shown != nil }
        let first = try XCTUnwrap(shown)
        await first.exportData()
        let file = try XCTUnwrap(first.exportURL)
        defer { first.clearExport() }
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))
        let before = creations
        state.revision += 1
        try await TestNetwork.wait { creations > before }
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path), "Settings value creation during a parent redraw must keep the active share")
    }

    func testClosingAnExportReallyRemovesTheFile() async throws {
        let data = try Stage2ContractTests.fixture("me-export.response")
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(body: data) } }
        let (model, _, _) = try await accountModel()
        await model.exportData()
        let file = try XCTUnwrap(model.exportURL)
        model.clearExport()
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
        XCTAssertNil(model.exportURL)
    }
}
