import Foundation
import Observation

/// The address and password a signup was submitted with, frozen at submission.
///
/// The check-your-inbox screen signs in with these once the link is clicked. Reading
/// the live form fields instead would let an edit made while the request was in
/// flight sign in with a password Supabase never saw (#88 review).
struct PendingSignup: Equatable, Sendable {
    let email: String
    let password: String
}

/// State of the check-your-inbox screen's Continue button.
///
/// Owns the frozen credentials and whether a sign-in is in flight, so the view can
/// stop the user leaving mid-request: a late success would otherwise sign in the
/// account they just walked away from.
@MainActor
@Observable
final class SignupConfirmation {
    enum State: Equatable, Sendable {
        case idle, checking, notConfirmed, failed(String)
    }

    let pending: PendingSignup
    private(set) var state: State = .idle

    init(pending: PendingSignup) {
        self.pending = pending
    }

    var isChecking: Bool { state == .checking }

    /// False while a sign-in is in flight. Every way off the screen reads this.
    var canLeave: Bool { !isChecking }

    /// Runs the sign-in once with the frozen credentials. A second tap while one is
    /// in flight is dropped.
    func continueAfterConfirming(
        signIn: (_ email: String, _ password: String) async -> ConfirmationCheck
    ) async {
        guard !isChecking else { return }
        state = .checking
        switch await signIn(pending.email, pending.password) {
        case .signedIn:
            // `AuthStore.state` flipped; the root router takes it to onboarding.
            state = .idle
        case .notConfirmedYet:
            state = .notConfirmed
        case .failed(let message):
            state = .failed(message)
        }
    }
}
