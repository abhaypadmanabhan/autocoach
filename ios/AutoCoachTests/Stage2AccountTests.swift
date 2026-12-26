import Foundation
import Supabase
import XCTest
@testable import AutoCoach

@MainActor
final class Stage2AccountTests: XCTestCase {
    override func setUp() async throws { UploadURLProtocol.state.withLock { $0 = .init() } }

    private func model() async throws -> (AccountDataController, AuthStore, SupabaseClient) {
        let (supabase, api, _) = try TestNetwork.clients()
        let auth = AuthStore(supabase: supabase)
        try await TestNetwork.wait { auth.state == .signedIn }
        return (AccountDataController(api: api, auth: auth), auth, supabase)
    }

    func testExportGETSharesUnchangedJSONAndServerFilename() async throws {
        let data = try Stage2ContractTests.fixture("me-export.response")
        UploadURLProtocol.state.withLock { state in
            state.respond = { _ in .init(body: data, headers: ["Content-Disposition": "attachment; filename=\"autocoach-export-2026-12-25.json\""]) }
        }
        let (model, _, _) = try await model()
        defer { model.clearExport() }
        await model.exportData()
        let url = try XCTUnwrap(model.exportURL)
        XCTAssertEqual(url.lastPathComponent, "autocoach-export-2026-12-25.json")
        XCTAssertEqual(try Data(contentsOf: url), data)
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.count, 1)
        let request = try XCTUnwrap(requests.first)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.path, "/me/export")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer fixture-access")
    }

    func testExportFailureDoesNotOfferAFileOrClearSession() async throws {
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: 500) } }
        let (model, auth, _) = try await model()
        await model.exportData()
        XCTAssertNil(model.exportURL)
        XCTAssertNotNil(model.errorMessage)
        XCTAssertEqual(auth.state, .signedIn)
    }

    func testTypedDELETEIsRequiredBeforeAnyRequest() async throws {
        let (model, _, _) = try await model()
        for invalid in ["", "delete", " DELETE", "DELETE "] {
            model.confirmation = invalid
            XCTAssertFalse(model.canDelete)
            await model.deleteAccount()
        }
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
    }

    func testAcceptedDeletionClearsSessionAndShowsDeletedSentence() async throws {
        try await acceptedDeletion("me-delete.response", notice: "Your account is deleted.")
    }

    func testPendingDeletionClearsSessionAndShowsServerSentence() async throws {
        try await acceptedDeletion("me-delete.pending.response", notice: "Your account is closed and sign-in is off. We are still removing some stored files and will keep retrying.")
    }

    private func acceptedDeletion(_ fixture: String, notice: String) async throws {
        let data = try Stage2ContractTests.fixture(fixture)
        UploadURLProtocol.state.withLock { state in
            state.respond = { $0.url!.path == "/me" ? .init(body: data) : .init() }
        }
        let (model, auth, supabase) = try await model()
        model.confirmation = "DELETE"
        XCTAssertTrue(model.canDelete)
        await model.deleteAccount()
        XCTAssertEqual(auth.state, .signedOut)
        XCTAssertNil(supabase.auth.currentSession)
        XCTAssertEqual(auth.accountNotice, notice)
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        let deletion = try XCTUnwrap(requests.first)
        XCTAssertEqual(deletion.httpMethod, "DELETE")
        XCTAssertEqual(deletion.url?.path, "/me")
        XCTAssertEqual(try JSONDecoder().decode(DeleteAccountRequest.self, from: XCTUnwrap(deletion.httpBody)).confirm, "DELETE")
        XCTAssertEqual(requests.filter { $0.url!.path == "/me" }.count, 1)
    }

    func test500DeletionKeepsSessionAndReportsNothingRemoved() async throws {
        try await refusedDeletion(500)
    }

    func test401DeletionIsNotRetriedAndKeepsSession() async throws {
        try await refusedDeletion(401)
    }

    private func refusedDeletion(_ status: Int) async throws {
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: status) } }
        let (model, auth, supabase) = try await model()
        model.confirmation = "DELETE"
        await model.deleteAccount()
        XCTAssertEqual(auth.state, .signedIn)
        XCTAssertNotNil(supabase.auth.currentSession)
        XCTAssertNil(auth.accountNotice)
        XCTAssertTrue(try XCTUnwrap(model.errorMessage).contains("Nothing was removed"))
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.count }, 1)
    }

    func testRepeatedDeleteTapCannotSendTwice() async throws {
        let data = try Stage2ContractTests.fixture("me-delete.response")
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(body: data, delay: 0.1) } }
        let (model, _, _) = try await model()
        model.confirmation = "DELETE"
        async let first: Void = model.deleteAccount()
        async let second: Void = model.deleteAccount()
        _ = await (first, second)
        XCTAssertEqual(UploadURLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/me" }.count }, 1)
    }

    func testSignupValidationAndRequestRequireAdultConfirmation() async throws {
        XCTAssertFalse(AuthValidation.isValidSignup(email: "student@example.com", password: "password123", ageConfirmed: false))
        XCTAssertTrue(AuthValidation.isValidSignup(email: "student@example.com", password: "password123", ageConfirmed: true))
        let (supabase, _, _) = try TestNetwork.clients()
        let auth = AuthStore(supabase: supabase)
        let refused = await auth.signUp(email: "student@example.com", password: "password123", ageConfirmed: false)
        XCTAssertEqual(refused, .failed("Confirm that you are 18 or older."))
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.isEmpty })
        let user = User(id: UUID(), appMetadata: [:], userMetadata: [:], aud: "authenticated", createdAt: Date(), updatedAt: Date())
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let body = try encoder.encode(user)
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(body: body) } }
        let outcome = await auth.signUp(email: "student@example.com", password: "password123", ageConfirmed: true)
        XCTAssertEqual(outcome, .confirmationRequired)
        let request = try XCTUnwrap(UploadURLProtocol.state.withLock { $0.requests.first })
        XCTAssertEqual(request.url?.path, "/auth/v1/signup")
        let json = try JSONDecoder().decode([String: JSONValue].self, from: XCTUnwrap(request.httpBody))
        guard case .object(let metadata) = json["data"] else { return XCTFail("Missing sign-up metadata") }
        XCTAssertEqual(metadata["age_confirmed_18"], .bool(true))
        XCTAssertNotNil(ISO8601DateFormatter().date(from: try XCTUnwrap(metadata["age_confirmed_at"]?.stringValue)))
    }

    func testAppleFirstUseWaitsForSavedAgeMetadata() async throws {
        let (supabase, _, _) = try TestNetwork.clients(apple: true)
        let auth = AuthStore(supabase: supabase)
        try await TestNetwork.wait { auth.state == .signedIn }
        XCTAssertTrue(auth.needsAppleAgeConfirmation)
        let user = User(id: supabase.auth.currentUser!.id, appMetadata: ["provider": .string("apple")],
                        userMetadata: AgeConfirmation.metadata(), aud: "authenticated", createdAt: Date(), updatedAt: Date())
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let data = try encoder.encode(user)
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(body: data) } }
        try await auth.confirmAppleAge()
        XCTAssertFalse(auth.needsAppleAgeConfirmation)
        let request = try XCTUnwrap(UploadURLProtocol.state.withLock { $0.requests.first })
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(request.url?.path, "/auth/v1/user")
        let json = try JSONDecoder().decode([String: JSONValue].self, from: XCTUnwrap(request.httpBody))
        guard case .object(let metadata) = json["data"] else { return XCTFail("Missing Apple metadata") }
        XCTAssertEqual(metadata["age_confirmed_18"], .bool(true))
        XCTAssertNotNil(metadata["age_confirmed_at"]?.stringValue)
    }

    func testConfirmedAppleAccountDoesNotAskAgain() async throws {
        let (supabase, _, _) = try TestNetwork.clients(metadata: AgeConfirmation.metadata(), apple: true)
        let auth = AuthStore(supabase: supabase)
        try await TestNetwork.wait { auth.state == .signedIn }
        XCTAssertFalse(auth.needsAppleAgeConfirmation)
    }

    func testFailedAppleMetadataSaveKeepsAgeGate() async throws {
        let (supabase, _, _) = try TestNetwork.clients(apple: true)
        let auth = AuthStore(supabase: supabase)
        try await TestNetwork.wait { auth.state == .signedIn }
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: 500) } }
        do { try await auth.confirmAppleAge(); XCTFail("Expected failure") } catch {}
        XCTAssertTrue(auth.needsAppleAgeConfirmation)
    }
}
