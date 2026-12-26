import Foundation
import os
import Supabase
import SwiftUI
import UIKit
import XCTest
@testable import AutoCoach

/// A screen-owned request is cancelled when the auth event replaces the screen.
private struct RecoveryScreen: View {
    let auth: AuthStore
    let api: APIClient
    let ended: () -> Void
    var body: some View {
        if auth.state == .signedIn {
            Text("Study screen").task {
                let _: OnboardingResponse? = try? await api.get("/onboarding")
                ended()
            }
        } else { Text("Welcome") }
    }
}

private final class SignOutLog: SupabaseLogger, Sendable {
    let emptySessionSignOuts = OSAllocatedUnfairLock(initialState: 0)
    func log(message: SupabaseLogMessage) {
        if message.function.hasPrefix("signOut"), message.level == .warning {
            emptySessionSignOuts.withLock { $0 += 1 }
        }
    }
}

/// Foundation's thread-safe defaults plus a lock-protected, one-shot scheduling checkpoint.
private final class RefusalRaceDefaults: UserDefaults, @unchecked Sendable {
    let beforeMarkRead = OSAllocatedUnfairLock<(@Sendable () -> Void)?>(initialState: nil)
    override func bool(forKey defaultName: String) -> Bool {
        if defaultName.hasPrefix("acx.deletion.unknown.") {
            let callback = beforeMarkRead.withLock { value in
                let callback = value
                value = nil
                return callback
            }
            callback?()
        }
        return super.bool(forKey: defaultName)
    }
}

@MainActor
final class Fix3RecoveryTests: XCTestCase {
    private let a = TestNetwork.userID
    private let b = "bbbbbbbb-2222-4222-8222-222222222222"
    private var folders: [URL] = []
    private var defaults: [(String, UserDefaults)] = []
    private var cancellations = 0

    override func setUp() async throws { Fix1URLProtocol.state.withLock { $0 = .init() } }
    override func tearDown() async throws {
        for folder in folders { try? FileManager.default.removeItem(at: folder) }
        for (name, values) in defaults { values.removePersistentDomain(forName: name) }
    }

    private struct Rig {
        let auth: AuthStore
        let api: APIClient
        let supabase: SupabaseClient
        let local: AccountLocalData
    }
    private func session(_ id: String, expired: Bool = false) -> Session {
        let now = Date()
        return Session(accessToken: "fixture-\(id)", tokenType: "bearer", expiresIn: 3600,
            expiresAt: now.timeIntervalSince1970 + (expired ? -60 : 3600), refreshToken: "fixture-refresh",
            user: User(id: UUID(uuidString: id)!, appMetadata: [:], userMetadata: [:], aud: "authenticated",
                       createdAt: now, updatedAt: now))
    }
    private func rig(expired: Bool = false, localInitial: Bool = true, values suppliedValues: UserDefaults? = nil, logger: (any SupabaseLogger)? = nil) throws -> Rig {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        folders.append(folder)
        let name = "fix3-\(UUID())"
        let values = suppliedValues ?? UserDefaults(suiteName: name)!
        defaults.append((name, values))
        let local = AccountLocalData(store: .init(directory: folder), balances: values, preferences: values,
                                    consent: .init(defaults: values), cancelReminders: { self.cancellations += 1 })
        local.store.write(["private": "A's concepts"], to: TodayModel.snapshotFileName)
        local.markUnknownDeletion(userID: a)
        local.consent.agree(for: a)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [Fix1URLProtocol.self]
        let supabase = SupabaseClient(supabaseURL: URL(string: "https://fix3.invalid")!, supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session(a, expired: expired))),
                                      storageKey: "fixture-session", autoRefreshToken: false, emitLocalSessionAsInitialSession: localInitial),
                           global: .init(session: URLSession(configuration: configuration), logger: logger)))
        let auth = AuthStore(supabase: supabase, localData: local)
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://fix3.invalid")!,
                            session: URLSession(configuration: configuration), auth: auth)
        return Rig(auth: auth, api: api, supabase: supabase, local: local)
    }
    private func missingRefreshToken() -> Fix1URLProtocol.Reply {
        .init(status: 400,
              body: Data(#"{"code":"refresh_token_not_found","message":"Invalid Refresh Token: Refresh Token Not Found"}"#.utf8),
              headers: ["X-Supabase-Api-Version": "2024-01-01"])
    }
    private func serveMissingAccount() {
        let refresh = missingRefreshToken()
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            request.url!.path == "/auth/v1/token" ? refresh : .init(status: 401, delay: 0.1)
        } }
    }
    private func host<V: View>(_ view: V) -> UIWindow {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = UIHostingController(rootView: view)
        window.isHidden = false
        return window
    }
    private func assertCleaned(_ r: Rig, file: StaticString = #filePath, line: UInt = #line) async throws {
        try await TestNetwork.wait { self.cancellations == 1 }
        XCTAssertEqual(r.auth.state, .signedOut, file: file, line: line)
        XCTAssertEqual(r.auth.accountNotice, AccountDataController.unknownDeletionOutcome, file: file, line: line)
        XCTAssertNil(r.supabase.auth.currentSession, file: file, line: line)
        XCTAssertFalse(r.local.hasUnknownDeletion(userID: a), file: file, line: line)
        XCTAssertFalse(r.local.consent.accepted(for: a), file: file, line: line)
        XCTAssertFalse(FileManager.default.fileExists(atPath: r.local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path), file: file, line: line)
        XCTAssertEqual(cancellations, 1, file: file, line: line)
    }

    func testReopeningWithinTheHourCleansAfterTheRootRequestIsCancelled() async throws {
        serveMissingAccount()
        let r = try rig(localInitial: false)
        let window = host(RootView(auth: r.auth, api: r.api))
        defer { window.isHidden = true }
        try await TestNetwork.wait { r.auth.state == .signedOut }
        try await assertCleaned(r)
        XCTAssertTrue(Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/onboarding" } })
    }

    func testReopeningAfterAnHourCleansWhenTheInitialSessionIsMissing() async throws {
        serveMissingAccount()
        let r = try rig(expired: true, localInitial: false)
        try await TestNetwork.wait { r.auth.state == .signedOut }
        try await assertCleaned(r)
        XCTAssertFalse(Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/onboarding" } })
    }

    func testSelfLoadingScreenCleansEvenWhenItsRequestIsCancelled() async throws {
        serveMissingAccount()
        let r = try rig()
        try await TestNetwork.wait { r.auth.state == .signedIn }
        var ended = false
        let window = host(RecoveryScreen(auth: r.auth, api: r.api, ended: { ended = true }))
        defer { window.isHidden = true }
        try await TestNetwork.wait { r.auth.state == .signedOut && ended }
        try await assertCleaned(r)
    }

    func testSignOutAfterUnknownDeletionCleansAndShowsTheNotice() async throws {
        serveMissingAccount()
        let r = try rig()
        try await TestNetwork.wait { r.auth.state == .signedIn }
        await r.auth.signOut()
        try await assertCleaned(r)
    }

    func testAlreadySignedOutCleanupNeverStartsAnotherSDKSignOut() async throws {
        let logger = SignOutLog()
        let r = try rig(logger: logger)
        r.local.clearDeletionMark(userID: a)
        try await TestNetwork.wait { r.auth.state == .signedIn }
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init() } }
        try await r.supabase.auth.signOut()
        XCTAssertNil(r.auth.userID)
        await r.auth.accountDeleted(userID: a, notice: AccountDataController.unknownDeletionOutcome)
        XCTAssertEqual(logger.emptySessionSignOuts.withLock { $0 }, 0,
                       "A cleanup after the SDK signed out must not schedule another SDK sign-out that could capture B")
        XCTAssertEqual(cancellations, 1)
    }

    func testOfflineExpiredTokenKeepsDeviceDataAndTheUnknownMark() async throws {
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(error: .notConnectedToInternet) } }
        let r = try rig(expired: true, localInitial: false)
        try await TestNetwork.wait { r.auth.state != .loading }
        XCTAssertEqual(r.auth.userID, a)
        XCTAssertNil(r.auth.accountNotice)
        XCTAssertTrue(r.local.hasUnknownDeletion(userID: a))
        XCTAssertEqual(cancellations, 0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: r.local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path))
    }

    func testNextAccountKeepsItsOwnDeviceDataAfterUnknownDeletionCleanup() async throws {
        let r = try rig()
        try await TestNetwork.wait { r.auth.state == .signedIn }
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init() } }
        await r.auth.signOut()
        try await assertCleaned(r)
        try await signInB(r)
        r.local.store.write(["private": "B's concepts"], to: TodayModel.snapshotFileName)
        r.local.consent.agree(for: b)
        let before = cancellations
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init() } }
        let _: [String: String] = try await r.api.get("/still-alive")
        XCTAssertEqual(r.auth.userID, b)
        XCTAssertEqual(r.auth.state, .signedIn)
        XCTAssertNil(r.auth.accountNotice)
        XCTAssertEqual(cancellations, before)
        XCTAssertTrue(r.local.consent.accepted(for: b))
        XCTAssertTrue(FileManager.default.fileExists(atPath: r.local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path))
    }

    private func signInB(_ r: Rig) async throws {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.dateEncodingStrategy = .iso8601
        let body = try encoder.encode(session(b))
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(body: body) } }
        await r.auth.signIn(email: "b@example.com", password: "password123")
        XCTAssertEqual(r.auth.userID, b)
    }

    func testLate401NeverRefreshesOrRetriesWithTheNextAccountsToken() async throws {
        let r = try rig()
        r.local.clearDeletionMark(userID: a)
        try await TestNetwork.wait { r.auth.state == .signedIn }
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            request.url!.path == "/older" ? .init(status: 401, delay: 0.4) : .init()
        } }
        let older = Task { let _: [String: String]? = try? await r.api.get("/older") }
        try await TestNetwork.wait { Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/older" } } }
        await r.auth.signOut()
        try await signInB(r)
        await older.value
        XCTAssertEqual(r.auth.userID, b)
        XCTAssertEqual(r.auth.state, .signedIn)
        let requests = Fix1URLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.filter { $0.url!.path == "/older" }.count, 1)
        XCTAssertFalse(requests.contains { $0.url!.query?.contains("refresh_token") == true })
    }

    func testAccountChangedDuringRefreshNeverRetriesOrSignsOutTheNextAccount() async throws {
        let r = try rig()
        r.local.clearDeletionMark(userID: a)
        try await TestNetwork.wait { r.auth.state == .signedIn }
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            request.url!.path == "/auth/v1/token" ? .init(delay: 0.4, error: .notConnectedToInternet) : .init(status: 401)
        } }
        let older = Task { let _: [String: String]? = try? await r.api.get("/older") }
        try await TestNetwork.wait { Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.query?.contains("refresh_token") == true } } }
        try await signInB(r)
        await older.value
        XCTAssertEqual(r.auth.userID, b)
        XCTAssertEqual(r.auth.state, .signedIn)
        let requests = Fix1URLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.filter { $0.url!.path == "/older" }.count, 1)
        XCTAssertFalse(requests.contains { $0.url!.path == "/auth/v1/logout" })
    }

    func testAccountChangedDuringRefusalCallbackNeverSignsOutTheNextAccount() async throws {
        let name = "fix3-race-\(UUID())"
        let values = RefusalRaceDefaults(suiteName: name)!
        defaults.append((name, values))
        let r = try rig(values: values)
        r.local.clearDeletionMark(userID: a)
        try await TestNetwork.wait { r.auth.state == .signedIn }
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.dateEncodingStrategy = .iso8601
        let bodyA = try encoder.encode(session(a))
        let bodyB = try encoder.encode(session(b))
        let releaseB = DispatchSemaphore(value: 0)
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            if request.url!.query?.contains("grant_type=password") == true {
                return .init(body: bodyB, beforeDelivery: { _ = releaseB.wait(timeout: .now() + 5) })
            }
            if request.url!.path == "/auth/v1/token" { return .init(body: bodyA) }
            return .init(status: 401)
        } }
        // The SDK updates its session off the main actor; keep that response paused
        // until the API has crossed both earlier identity checks and calls AuthStore.
        let supabase = r.supabase
        let next = Task.detached { try await supabase.auth.signIn(email: "b@example.com", password: "password123") }
        defer { releaseB.signal(); next.cancel() }
        try await TestNetwork.wait { Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.query?.contains("grant_type=password") == true } } }
        let b = self.b
        let observedB = OSAllocatedUnfairLock(initialState: false)
        values.beforeMarkRead.withLock { $0 = {
            releaseB.signal()
            let deadline = Date().addingTimeInterval(2)
            while supabase.auth.currentUser?.id.uuidString.lowercased() != b, Date() < deadline {
                Thread.sleep(forTimeInterval: 0.001)
            }
            observedB.withLock { $0 = supabase.auth.currentUser?.id.uuidString.lowercased() == b }
        } }
        let _: [String: String]? = try? await r.api.get("/older")
        _ = try await next.value
        try await TestNetwork.wait { r.auth.state == .signedIn }
        XCTAssertTrue(observedB.withLock { $0 }, "B must sign in while the API awaits the refusal callback")
        XCTAssertEqual(r.auth.userID, b)
        XCTAssertEqual(r.auth.state, .signedIn)
        XCTAssertFalse(Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/auth/v1/logout" } })
    }

    func testTryAgainAfterAccountChangeSendsNoRegistrationOrUpload() async throws {
        let r = try rig()
        r.local.clearDeletionMark(userID: a)
        try await TestNetwork.wait { r.auth.state == .signedIn }
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            switch request.url!.path {
            case "/documents/upload-url": return .init(body: grant)
            case "/documents/register": return .init(status: 503)
            default: return .init()
            }
        } }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [Fix1URLProtocol.self]
        let upload = DocumentUploadController(api: r.api, supabase: r.supabase, consent: r.local.consent,
            uploader: .init(configuration: configuration), timing: .init(retryDelay: .milliseconds(10)))
        defer { upload.cancelInFlight() }
        let file = r.local.store.directory.appendingPathComponent("study.pdf")
        try Data("%PDF fixture".utf8).write(to: file)
        upload.start(with: file)
        try await TestNetwork.wait { upload.failure == .registrationRetryable }
        await r.auth.signOut()
        try await signInB(r)
        let before = Fix1URLProtocol.state.withLock { $0.requests.count }
        upload.retry()
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(Fix1URLProtocol.state.withLock { $0.requests.count }, before)
        XCTAssertEqual(upload.phase, .consent)
    }
}
