import Foundation
import os
import Supabase
import XCTest
@testable import AutoCoach

/// The Review tab's model against an in-process HTTP fixture (``UploadURLProtocol``,
/// shared with the upload tests). No request can reach a real backend.
@MainActor
final class ReviewModelTests: XCTestCase {
    private var online = true

    override func setUp() async throws {
        UploadURLProtocol.state.withLock { $0 = .init() }
        online = true
    }

    private func makeModel() throws -> ReviewModel {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadURLProtocol.self]
        let user = User(id: UUID(uuidString: DocumentUploadTests.userID)!, appMetadata: [:],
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
        return ReviewModel(api: api, isOnline: { [unowned self] in self.online })
    }

    private nonisolated static func dueBody(_ concepts: [(String, Int)]) -> Data {
        let rows = concepts.enumerated().map { index, concept in
            """
            {"id":"c\(index)","name":"\(concept.0)","document_id":"d1",\
            "mastery_score":\(Double(concept.1) / 100),"mastery_percent":\(concept.1)}
            """
        }
        return Data("""
        {"count":\(concepts.count),"due_concepts":[\(rows.joined(separator: ","))],\
        "rules":{"mastery_below":0.75,"stale_days":2}}
        """.utf8)
    }

    private nonisolated static let sessionBody = Data("""
    {"session_id":"s1","document_id":"d1","difficulty":"medium","total_questions":3,
     "first_question":{"question_id":"q1","question_number":1,"total_questions":3,
     "question_type":"text_tf","question_text":"Hashing is consistent.","options":null,
     "difficulty":"medium"}}
    """.utf8)

    /// `URL.path` drops a trailing slash, so `/quiz/sessions/` is matched as
    /// `/quiz/sessions`; `testStartReview…` asserts the slash survives on the wire.
    private func requests(path: String) -> [URLRequest] {
        UploadURLProtocol.state.withLock { $0.requests }.filter { $0.url?.path == path }
    }

    // MARK: - Load

    func testLoadListsEveryDueConceptWeakestFirstWithMatchingCount() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { request in
                guard request.url?.path == "/review/today" else { return .init(status: 500) }
                return .init(body: Self.dueBody([("Paxos", 60), ("Raft", 10), ("Gossip", 35),
                                                 ("Quorums", 72), ("Vector clocks", 0)]))
            }
        }
        let model = try makeModel()

        await model.load()

        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(model.concepts.map(\.name), ["Vector clocks", "Raft", "Gossip", "Paxos", "Quorums"])
        XCTAssertEqual(model.dueCount, 5)
        let query = requests(path: "/review/today").first?.url?.query
        XCTAssertEqual(query, "limit=20")
    }

    func testNothingDueIsAReadyEmptyQueue() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { _ in .init(body: Self.dueBody([])) }
        }
        let model = try makeModel()

        await model.load()

        XCTAssertEqual(model.phase, .ready)
        XCTAssertTrue(model.concepts.isEmpty)
        XCTAssertEqual(model.dueCount, 0)
    }

    func testOfflineShowsOfflineThenRetryLoadsTheList() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { _ in .init(body: Self.dueBody([("Raft", 10), ("Paxos", 60)])) }
        }
        let model = try makeModel()
        online = false

        await model.load()

        XCTAssertEqual(model.phase, .offline)
        XCTAssertTrue(requests(path: "/review/today").isEmpty, "offline must not wait on a request")

        online = true
        await model.load()

        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(model.dueCount, 2)
    }

    func testServerErrorIsAFailureNotOffline() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { _ in .init(status: 500, body: Data(#"{"detail":"boom"}"#.utf8)) }
        }
        let model = try makeModel()

        await model.load()

        guard case .failed = model.phase else {
            return XCTFail("expected .failed, got \(model.phase)")
        }
    }

    /// Waits until the fixture has seen `count` queue requests, so a test can
    /// order overlapping loads on the wire.
    private func waitForQueueRequests(_ count: Int) async throws {
        for _ in 0..<200 where requests(path: "/review/today").count < count {
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertEqual(requests(path: "/review/today").count, count)
    }

    /// The first queue request answers slowly with the queue as it was before a
    /// review; every later request answers at once with the drained queue.
    private func respondStaleFirstThenFresh(staleStatus: Int = 200) {
        // `respond` runs inside the fixture's lock, so it keeps its own count.
        let seen = OSAllocatedUnfairLock(initialState: 0)
        UploadURLProtocol.state.withLock {
            $0.respond = { request in
                guard request.url?.path == "/review/today" else { return .init(status: 500) }
                if seen.withLock({ $0 += 1; return $0 }) == 1 {
                    return staleStatus == 200
                        ? .init(body: Self.dueBody([("Raft", 10), ("Paxos", 60), ("Gossip", 35)]), delay: 0.8)
                        : .init(status: staleStatus, body: Data(#"{"detail":"boom"}"#.utf8), delay: 0.8)
                }
                return .init(body: Self.dueBody([("Paxos", 60)]))
            }
        }
    }

    func testAnOlderLoadLandingLastCannotOverwriteANewerQueue() async throws {
        respondStaleFirstThenFresh()
        let model = try makeModel()

        let stale = Task { await model.load() }
        try await waitForQueueRequests(1)
        await model.load()
        XCTAssertEqual(model.concepts.map(\.name), ["Paxos"])

        await stale.value

        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(model.concepts.map(\.name), ["Paxos"], "the stale response put finished concepts back")
        XCTAssertEqual(model.dueCount, 1)
    }

    func testAnOlderFailureLandingLastCannotReplaceANewerQueue() async throws {
        respondStaleFirstThenFresh(staleStatus: 500)
        let model = try makeModel()

        let stale = Task { await model.load() }
        try await waitForQueueRequests(1)
        await model.load()
        await stale.value

        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(model.dueCount, 1)
    }

    // MARK: - Start review

    func testStartReviewCreatesAQuotaFreeReviewSessionAndPresentsTheQuiz() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { request in
                request.url?.path == "/quiz/sessions" ? .init(body: Self.sessionBody) : .init(status: 500)
            }
        }
        let model = try makeModel()

        await model.startReview()

        let post = try XCTUnwrap(requests(path: "/quiz/sessions").first)
        XCTAssertEqual(post.httpMethod, "POST")
        XCTAssertEqual(post.url?.absoluteString, "https://backend.autocoach.test/quiz/sessions/")
        let body = try XCTUnwrap(
            JSONSerialization.jsonObject(with: XCTUnwrap(post.httpBody)) as? [String: Any]
        )
        XCTAssertEqual(body["mode"] as? String, "review")
        // The server picks the document and the length for a review session.
        XCTAssertNil(body["document_id"])
        XCTAssertNil(body["num_questions"])
        XCTAssertTrue(model.showQuiz)
        XCTAssertEqual(model.presentedEngine?.sessionId, "s1")
        XCTAssertFalse(model.isStarting)
    }

    func testStartReviewWhenQueueDrainedReloadsInsteadOfErroring() async throws {
        UploadURLProtocol.state.withLock {
            $0.respond = { request in
                request.url?.path == "/quiz/sessions"
                    ? .init(status: 404, body: Data(#"{"detail":"Nothing due"}"#.utf8))
                    : .init(body: Self.dueBody([]))
            }
        }
        let model = try makeModel()

        await model.startReview()

        XCTAssertFalse(model.showQuiz)
        XCTAssertEqual(model.toast?.kind, .info)
        XCTAssertEqual(requests(path: "/review/today").count, 1)
        XCTAssertEqual(model.phase, .ready)
        XCTAssertEqual(model.dueCount, 0)
    }
}
