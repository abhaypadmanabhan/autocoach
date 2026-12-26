import Foundation
import Supabase
import XCTest
@testable import AutoCoach

/// The server refuses quizzes and reviews with the same 429 shape and tells
/// them apart by `type`. Reviews have their own cap, so a refused review must
/// leave the quiz quota alone.
@MainActor
final class DailyLimitTests: XCTestCase {
    private let reviewMessage = "You've reached your daily review limit of 5."
    private let quizMessage = "You've reached your daily quiz limit of 7."
    private let concept = DueConcept(id: "concept", name: "Osmosis", document_id: "document",
                                     mastery_score: 0.4, mastery_percent: 40)

    override func setUp() async throws {
        UploadURLProtocol.state.withLock { $0 = .init() }
    }

    private nonisolated static func refusal(type: String?, limit: Int, message: String) -> Data {
        var detail: [String: Any] = ["error": "daily_limit_reached", "limit": limit, "message": message]
        detail["type"] = type
        return try! JSONSerialization.data(withJSONObject: ["detail": detail])
    }

    /// A Today model whose every request is refused with `body`, and whose
    /// credit count starts the day unused.
    private func makeModel(refusedWith body: Data) throws -> TodayModel {
        UploadURLProtocol.state.withLock { $0.respond = { _ in .init(status: 429, body: body) } }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadURLProtocol.self]
        let user = User(id: UUID(), appMetadata: [:], userMetadata: [:], aud: "authenticated",
                        createdAt: Date(), updatedAt: Date())
        let session = Session(accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
                              expiresAt: Date().timeIntervalSince1970 + 3600,
                              refreshToken: "fixture-refresh", user: user)
        let supabase = SupabaseClient(
            supabaseURL: URL(string: "https://storage.autocoach.test")!,
            supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session)), storageKey: "fixture-session",
                                      autoRefreshToken: false, emitLocalSessionAsInitialSession: true),
                           global: .init(session: URLSession(configuration: configuration)))
        )
        let store = AppGroupStore(groupIdentifier: "group.autocoach.daily-limit-tests")
        store.write(CreditLedger(), to: CreditsStore.fileName)
        return TodayModel(
            api: APIClient(supabase: supabase, baseURL: URL(string: "https://backend.autocoach.test")!,
                           session: URLSession(configuration: configuration)),
            credits: CreditsStore(store: store),
            store: store
        )
    }

    func testRefusedReviewLeavesQuizzesAvailableAndShowsTheServersMessage() async throws {
        let model = try makeModel(refusedWith: Self.refusal(type: "review", limit: 5, message: reviewMessage))
        await model.startReview()

        XCTAssertFalse(model.quotaBlocked, "a refused review must not block quiz starts")
        XCTAssertFalse(model.credits.isExhausted)
        XCTAssertEqual(model.credits.used, 0)
        XCTAssertEqual(model.toast?.message, reviewMessage)
        XCTAssertEqual(model.toast?.kind, .info, "a daily limit is not a failure")
        XCTAssertNil(model.starting)
        XCTAssertFalse(model.showQuiz)
    }

    func testRefusedQuizStillUsesUpTheQuota() async throws {
        let model = try makeModel(refusedWith: Self.refusal(type: "quiz", limit: 7, message: quizMessage))
        await model.startFocused(on: concept)

        XCTAssertTrue(model.quotaBlocked)
        XCTAssertTrue(model.credits.ledger.serverExhausted)
        XCTAssertEqual(model.credits.total, 7)
        XCTAssertEqual(model.toast?.message, quizMessage)
        XCTAssertEqual(model.toast?.kind, .info)
    }

    func testOnlyTheReviewTypeIsReadAsTheReviewCap() {
        let review = APIErrorDecoder.decode(
            status: 429, body: Self.refusal(type: "review", limit: 5, message: reviewMessage))
        if case .dailyQuota = review { XCTFail("the review cap was read as the quiz quota") }
        XCTAssertEqual(review.errorDescription, reviewMessage)
        XCTAssertFalse(review.isTransient)

        for type in ["quiz", nil] {
            let quiz = APIErrorDecoder.decode(
                status: 429, body: Self.refusal(type: type, limit: 7, message: quizMessage))
            guard case .dailyQuota(let limit, let message) = quiz else { return XCTFail("\(quiz)") }
            XCTAssertEqual(limit, 7)
            XCTAssertEqual(message, quizMessage)
        }
    }
}
