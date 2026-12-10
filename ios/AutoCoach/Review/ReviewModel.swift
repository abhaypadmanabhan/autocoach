import Foundation
import Observation

/// Loader + actions for ``ReviewView``: the full due queue from
/// `GET /review/today`, and one action that starts a **review** session.
///
/// Deliberately holds no ``CreditsStore``. A review session is quota-free
/// server-side (`mode: "review"` skips `consume_quiz_usage_or_429`), so this
/// screen has no way to spend or record a credit — the guarantee is structural,
/// not a convention someone has to remember.
@MainActor
@Observable
final class ReviewModel {
    enum Phase: Equatable {
        case loading
        case ready
        /// A real failure with a message worth showing.
        case failed(String)
        /// No usable network path, or the request never reached the server.
        case offline
    }

    /// The server clamps `limit` to 1…20; asking for the ceiling shows the whole
    /// queue the API will give us.
    static let fetchLimit = 20

    private(set) var phase: Phase = .loading
    /// Lowest mastery first. Sorted here because the endpoint's order is not
    /// part of its contract.
    private(set) var concepts: [DueConcept] = []
    private(set) var isStarting = false
    var toast: ACXToast?

    // Presentation of the quiz cover.
    private(set) var presentedEngine: QuizEngine?
    var showQuiz = false

    /// Bumped by every ``load()``. Refreshes overlap (pull, the Refresh button,
    /// foregrounding, the post-quiz reload), and an older request can land after
    /// a newer one; only the latest load may write state, so a queue fetched
    /// before a review can never put finished concepts back on screen.
    private var loadGeneration = 0

    let api: APIClient
    private let isOnline: @MainActor () -> Bool

    /// `isOnline` is injectable so tests can drive the offline state without
    /// touching the device's network. The app passes a started
    /// ``NetworkReachability``.
    init(api: APIClient, isOnline: @escaping @MainActor () -> Bool) {
        self.api = api
        self.isOnline = isOnline
    }

    convenience init(api: APIClient, reachability: NetworkReachability) {
        reachability.start()
        self.init(api: api, isOnline: { reachability.isOnline })
    }

    /// The header count. Derived from the list itself so the number on screen
    /// can never disagree with the rows under it.
    var dueCount: Int { concepts.count }

    // MARK: - Load

    func load() async {
        loadGeneration += 1
        let generation = loadGeneration
        // Keep the current list on screen during a refresh; only a cold load
        // (or a retry from an error) shows the loading state.
        if phase != .ready { phase = .loading }

        guard isOnline() else {
            phase = .offline
            return
        }

        let result: Result<ReviewTodayResponse, Error>
        do {
            result = .success(try await api.get(
                "/review/today",
                query: [URLQueryItem(name: "limit", value: String(Self.fetchLimit))]
            ))
        } catch {
            result = .failure(error)
        }
        // A newer load started while this one was in flight: its answer wins.
        guard generation == loadGeneration else { return }

        switch result {
        case .success(let response):
            concepts = response.due_concepts.sorted { $0.mastery_percent < $1.mastery_percent }
            phase = .ready
        case .failure(let error as APIError):
            if case .network = error {
                phase = .offline
            } else {
                phase = .failed(error.errorDescription ?? "Couldn't load your review queue.")
            }
        case .failure(let error):
            phase = .failed(error.localizedDescription)
        }
    }

    // MARK: - Actions

    /// Start the free review session. The server picks the most-due document.
    func startReview() async {
        guard !isStarting else { return }
        isStarting = true
        defer { isStarting = false }

        do {
            let created: SessionCreateResponse = try await api.post(
                "/quiz/sessions/",
                body: ReviewSessionCreateRequest()
            )
            presentedEngine = QuizEngine(api: api, created: created)
            showQuiz = true
        } catch let error as APIError {
            if case .http(let status, _) = error, status == 404 {
                // The queue drained since we loaded it: a good outcome, so
                // resync rather than show an error.
                toast = .info("Nothing is due right now — you're ahead.")
                await load()
            } else {
                toast = .error(error.errorDescription ?? "Couldn't start the review.")
            }
        } catch {
            toast = .error(error.localizedDescription)
        }
    }

    func quizDismissed() {
        presentedEngine = nil
        showQuiz = false
    }
}
