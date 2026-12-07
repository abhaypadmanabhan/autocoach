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

/// The signup screen's state: the form, the submission, and which phase shows.
///
/// Lives outside the view so the rules the view relies on are testable: what is
/// submitted is frozen at the tap, and ``canLeave`` is false while any request
/// that could sign someone in is in flight.
@MainActor
@Observable
final class SignupFlow {
    enum Phase: Equatable { case form, checkInbox }

    var email = ""
    var password = ""
    private(set) var phase: Phase = .form
    private(set) var submitting = false
    private(set) var duplicate = false
    private(set) var failure: String?
    private(set) var confirmation: SignupConfirmation?

    /// Every way off the screen (back, swipe-back, the in-screen links) reads this.
    var canLeave: Bool { !submitting && (confirmation?.canLeave ?? true) }

    var isValid: Bool { AuthValidation.isValidSignup(email: email, password: password) }

    typealias SignUp = @MainActor (_ email: String, _ password: String) async -> SignUpOutcome

    /// Submits the form. The screen is busy (``canLeave`` false) before this
    /// returns, so a tap on an exit cannot land between the tap on Create account
    /// and the request; the request itself runs on the returned task.
    @discardableResult
    func startSubmit(signUp: @escaping SignUp) -> Task<Void, Never>? {
        guard !submitting, isValid else { return nil }
        submitting = true
        duplicate = false
        failure = nil
        // Freeze what is submitted: the fields stay editable while the request runs.
        let pending = PendingSignup(email: AuthValidation.normalized(email), password: password)
        return Task { await self.finishSubmit(pending, outcome: signUp(pending.email, pending.password)) }
    }

    private func finishSubmit(_ pending: PendingSignup, outcome: SignUpOutcome) {
        switch outcome {
        case .signedIn:
            // `AuthStore.state` flipped; the root router takes it from here.
            break
        case .confirmationRequired:
            confirmation = SignupConfirmation(pending: pending)
            phase = .checkInbox
        case .duplicateAccount:
            duplicate = true
        case .failed(let message):
            failure = message
        }
        submitting = false
    }

    /// Back to the form. The old ``SignupConfirmation`` is dropped whole, so a
    /// Resend still in flight for the previous address reports into an object
    /// nobody shows.
    func useDifferentEmail() {
        guard canLeave else { return }
        confirmation = nil
        phase = .form
    }
}

/// State of the check-your-inbox screen for one submitted address.
///
/// Owns the frozen credentials, whether a sign-in is in flight (so the view can
/// stop the user leaving mid-request: a late success would otherwise sign in the
/// account they just walked away from) and the Resend result for this address.
@MainActor
@Observable
final class SignupConfirmation {
    enum State: Equatable, Sendable {
        case idle, checking, notConfirmed, failed(String)
    }

    enum ResendState: Equatable, Sendable {
        case idle, sending, sent, throttled, failed(String)
    }

    let pending: PendingSignup
    private(set) var state: State = .idle
    private(set) var resendState: ResendState = .idle
    /// True once a sign-in proved the link was opened. The steps list reads it.
    private(set) var linkOpened = false

    init(pending: PendingSignup) {
        self.pending = pending
    }

    var isChecking: Bool { state == .checking }

    /// False while a sign-in is in flight.
    var canLeave: Bool { !isChecking }

    /// Steps done out of three: account created, link opened, back in the app.
    var stepsDone: Int { linkOpened ? 3 : 1 }

    typealias SignIn = @MainActor (_ email: String, _ password: String) async -> ConfirmationCheck

    /// Continue: runs the sign-in once with the frozen credentials. A second tap
    /// while one is in flight is dropped (returns nil).
    @discardableResult
    func startContinue(signIn: @escaping SignIn) -> Task<Void, Never>? {
        startCheck(quietly: false, signIn: signIn)
    }

    /// The app came back to the foreground, most likely from the email or the
    /// confirmation page. Tries the same sign-in so the screen resolves without a
    /// tap, but says nothing when the link has not been opened: the person may
    /// only have switched apps.
    @discardableResult
    func startReturnCheck(signIn: @escaping SignIn) -> Task<Void, Never>? {
        startCheck(quietly: true, signIn: signIn)
    }

    /// Marks the screen busy before returning, so no exit can be tapped between
    /// the trigger (a tap, the app coming back) and the sign-in starting. Doing
    /// this inside the task instead left that gap open: an exit taken there let
    /// the late sign-in log in the account the user had walked away from (#88
    /// review round 3).
    private func startCheck(quietly: Bool, signIn: @escaping SignIn) -> Task<Void, Never>? {
        guard !isChecking else { return nil }
        let before = state
        state = .checking
        let pending = pending
        return Task {
            let result = await signIn(pending.email, pending.password)
            self.finishCheck(result, quietly: quietly, before: before)
        }
    }

    private func finishCheck(_ result: ConfirmationCheck, quietly: Bool, before: State) {
        switch result {
        case .signedIn:
            // `AuthStore.state` flipped; the root router takes it to onboarding.
            linkOpened = true
            state = .idle
        case .notConfirmedYet:
            state = quietly ? before : .notConfirmed
        case .failed(let message):
            state = quietly ? before : .failed(message)
        }
    }

    /// Re-sends the link to this address. A tap while one is sending is dropped.
    func resend(send: (_ email: String) async -> AuthEmailOutcome) async {
        guard resendState != .sending else { return }
        resendState = .sending
        switch await send(pending.email) {
        case .sent:                resendState = .sent
        case .rateLimited:         resendState = .throttled
        case .failed(let message): resendState = .failed(message)
        }
    }
}

/// The sign-in screen's submission, and its recovery for an unconfirmed address.
///
/// Relaunching the app drops the check-your-inbox screen and its Resend. An
/// expired or failed confirmation link sends the person to sign in, so sign-in
/// has to tell "not confirmed yet" apart from a wrong password and offer Resend
/// for that address there (#88 review round 4).
@MainActor
@Observable
final class LoginFlow {
    private(set) var signingIn = false
    private(set) var failure: String?
    /// Set when Supabase refused the sign-in because the address is not
    /// confirmed: holds that address and its Resend state.
    private(set) var unconfirmed: SignupConfirmation?

    /// Starts a sign-in with what was typed. Busy before it returns; a tap while
    /// one is in flight is dropped (returns nil).
    @discardableResult
    func startSignIn(email: String, password: String,
                     signIn: @escaping SignupConfirmation.SignIn) -> Task<Void, Never>? {
        guard !signingIn else { return nil }
        signingIn = true
        failure = nil
        let pending = PendingSignup(email: AuthValidation.normalized(email), password: password)
        return Task { self.finish(await signIn(pending.email, pending.password), pending) }
    }

    private func finish(_ result: ConfirmationCheck, _ pending: PendingSignup) {
        switch result {
        case .signedIn:
            // `AuthStore.state` flipped; the root router takes it from here.
            unconfirmed = nil
        case .notConfirmedYet:
            // Same address again keeps its Resend result on screen.
            if unconfirmed?.pending.email != pending.email {
                unconfirmed = SignupConfirmation(pending: pending)
            }
        case .failed(let message):
            failure = message
            unconfirmed = nil
        }
        signingIn = false
    }
}
