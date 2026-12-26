import Foundation
import Supabase
import XCTest
@testable import AutoCoach

@MainActor
final class Fix2RecoveryTests: XCTestCase {
    private let a = TestNetwork.userID
    private let b = "bbbbbbbb-2222-4222-8222-222222222222"
    private var folders: [URL] = []
    override func setUp() async throws { Fix1URLProtocol.state.withLock { $0 = .init() } }
    override func tearDown() async throws { for folder in folders { try? FileManager.default.removeItem(at: folder) } }

    private func session(_ id: String) -> Session {
        let now = Date()
        return Session(accessToken: "fixture-\(id)", tokenType: "bearer", expiresIn: 3600,
            expiresAt: now.timeIntervalSince1970 + 3600, refreshToken: "fixture-refresh",
            user: User(id: UUID(uuidString: id)!, appMetadata: [:], userMetadata: [:], aud: "authenticated", createdAt: now, updatedAt: now))
    }

    private func clients(_ localData: AccountLocalData) async throws -> (AccountDataController, AuthStore, APIClient, SupabaseClient) {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Fix1URLProtocol.self]
        let supabase = SupabaseClient(supabaseURL: URL(string: "https://fix2.invalid")!, supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session(a))), storageKey: "fixture-session",
                                      autoRefreshToken: false, emitLocalSessionAsInitialSession: true),
                           global: .init(session: URLSession(configuration: config))))
        let auth = AuthStore(supabase: supabase, localData: localData)
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://fix2.invalid")!, session: URLSession(configuration: config), auth: auth)
        try await TestNetwork.wait { auth.state == .signedIn }
        return (AccountDataController(api: api, auth: auth), auth, api, supabase)
    }

    private func data(cancel: @escaping @MainActor () -> Void = {}) -> AccountLocalData {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        folders.append(folder)
        let defaults = UserDefaults(suiteName: "fix2-\(UUID())")!
        return AccountLocalData(store: .init(directory: folder), balances: defaults, preferences: defaults,
                                consent: .init(defaults: defaults), cancelReminders: { cancel() })
    }

    func testUnknownDeletionThenCancelAnd401RunsCleanupAndShowsWelcomeNotice() async throws {
        var cancellations = 0
        let local = data { cancellations += 1 }
        local.store.write(["private": "topics"], to: TodayModel.snapshotFileName)
        local.consent.agree(for: a)
        Fix1URLProtocol.state.withLock { $0.respond = { request in
            if request.url!.path == "/me" { return .init(error: .timedOut) }
            return .init(status: request.url!.path == "/auth/v1/token" ? 400 : 401)
        } }
        let (model, auth, api, supabase) = try await clients(local)
        model.confirmation = "DELETE"
        await model.deleteAccount()
        XCTAssertEqual(model.errorMessage, AccountDataController.unknownDeletionOutcome)
        XCTAssertTrue(local.hasUnknownDeletion(userID: a))
        // Closing the deletion sheet does not send another DELETE.
        let _: OnboardingResponse? = try? await api.get("/onboarding")
        try await TestNetwork.wait { auth.state == .signedOut && cancellations == 1 }
        XCTAssertEqual(auth.accountNotice, AccountDataController.unknownDeletionOutcome)
        XCTAssertNil(supabase.auth.currentSession)
        XCTAssertFalse(local.consent.accepted(for: a))
        XCTAssertFalse(local.hasUnknownDeletion(userID: a))
        XCTAssertFalse(FileManager.default.fileExists(atPath: local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path))
        XCTAssertEqual(Fix1URLProtocol.state.withLock { $0.requests.filter { $0.httpMethod == "DELETE" }.count }, 1)
    }

    func testSuccessfulRequestDropsUnknownMarkBeforeLaterOrdinary401() async throws {
        var cancellations = 0
        let local = data { cancellations += 1 }
        local.store.write(["private": "topics"], to: TodayModel.snapshotFileName)
        let (model, auth, api, _) = try await clients(local)
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(error: .networkConnectionLost) } }
        model.confirmation = "DELETE"
        await model.deleteAccount()
        XCTAssertTrue(local.hasUnknownDeletion(userID: a))
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init() } }
        let _: [String: String] = try await api.get("/still-alive")
        XCTAssertFalse(local.hasUnknownDeletion(userID: a))
        Fix1URLProtocol.state.withLock { $0.respond = { request in .init(status: request.url!.path == "/auth/v1/token" ? 400 : 401) } }
        let _: [String: String]? = try? await api.get("/expired")
        try await TestNetwork.wait { auth.state == .signedOut }
        XCTAssertNil(auth.accountNotice)
        XCTAssertEqual(cancellations, 0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path))
    }

    func testUnknownMarkSurvivesRecreatingAccountStateAndStaysScopedToUser() async throws {
        let local = data()
        let (model, _, _, _) = try await clients(local)
        Fix1URLProtocol.state.withLock { $0.respond = { _ in .init(status: 502) } }
        model.confirmation = "DELETE"
        await model.deleteAccount()
        let recreated = AccountLocalData(store: local.store, balances: local.balances, preferences: local.preferences,
                                         consent: local.consent, cancelReminders: {})
        let (_, auth, _, _) = try await clients(recreated)
        let refusedB = await auth.accountRequestRefused(userID: b)
        XCTAssertFalse(refusedB)
        XCTAssertTrue(recreated.hasUnknownDeletion(userID: a))
        let refusedA = await auth.accountRequestRefused(userID: a)
        XCTAssertTrue(refusedA)
        XCTAssertEqual(auth.accountNotice, AccountDataController.unknownDeletionOutcome)
    }

    func testLateDeletionReplyLeavesNextAccountAndItsDeviceDataAlone() async throws {
        for reply: Fix1URLProtocol.Reply in [.init(body: Data(#"{"status":"deleted"}"#.utf8), delay: 0.4),
                                            .init(status: 401, delay: 0.4), .init(status: 500, delay: 0.4),
                                            .init(delay: 0.4, error: .timedOut)] {
            var cancellations = 0
            let local = data { cancellations += 1 }
            local.consent.agree(for: a)
            local.consent.agree(for: b)
            local.markUnknownDeletion(userID: a)
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            encoder.keyEncodingStrategy = .convertToSnakeCase
            let bodyB = try encoder.encode(session(b))
            Fix1URLProtocol.state.withLock { $0 = .init(); $0.respond = { request in
                request.url!.path == "/me" ? reply : .init(body: bodyB)
            } }
            let (model, auth, _, supabase) = try await clients(local)
            model.confirmation = "DELETE"
            let deletion = Task { await model.deleteAccount() }
            try await TestNetwork.wait { Fix1URLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/me" } } }
            await auth.signOut()
            await auth.signIn(email: "b@example.com", password: "password123")
            cancellations = 0
            local.store.write(["private": "B's topics"], to: TodayModel.snapshotFileName)
            let export = AccountDataController.exportDirectory.appendingPathComponent("next-account.json")
            try FileManager.default.createDirectory(at: AccountDataController.exportDirectory, withIntermediateDirectories: true)
            try Data("B's active export".utf8).write(to: export)
            defer { try? FileManager.default.removeItem(at: export) }
            await deletion.value
            XCTAssertEqual(auth.state, .signedIn)
            XCTAssertEqual(supabase.auth.currentUser?.id.uuidString.lowercased(), b)
            XCTAssertNotNil(supabase.auth.currentSession)
            XCTAssertTrue(local.consent.accepted(for: b))
            XCTAssertFalse(local.consent.accepted(for: a))
            XCTAssertFalse(local.hasUnknownDeletion(userID: a))
            XCTAssertNil(auth.accountNotice)
            XCTAssertEqual(cancellations, 0)
            XCTAssertTrue(FileManager.default.fileExists(atPath: local.store.directory.appendingPathComponent(TodayModel.snapshotFileName).path))
            XCTAssertTrue(FileManager.default.fileExists(atPath: export.path), "A's late deletion reply must leave B's active share intact")
        }
    }

    func testAppLaunchPurgesAnExportLeftByAnInterruptedShare() throws {
        let directory = AccountDataController.exportDirectory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let file = directory.appendingPathComponent("interrupted.json")
        try Data("private study export".utf8).write(to: file)
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))
        AccountDataController.purgeAbandonedExports()
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
    }
}
