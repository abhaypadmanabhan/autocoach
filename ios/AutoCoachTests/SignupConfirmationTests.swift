import Testing
@testable import AutoCoach

/// The check-your-inbox Continue (#88 review): it must sign in with what was
/// submitted, and it must hold the user on the screen while that sign-in runs.
@MainActor
struct SignupConfirmationTests {
    private let pending = PendingSignup(email: "new@example.com", password: "submitted-pass")

    @Test func signsInWithTheCredentialsFrozenAtSubmission() async {
        let model = SignupConfirmation(pending: pending)
        var seen: [(String, String)] = []

        await model.continueAfterConfirming { email, password in
            seen.append((email, password))
            return .signedIn
        }

        #expect(seen.count == 1)
        #expect(seen.first?.0 == "new@example.com")
        #expect(seen.first?.1 == "submitted-pass")
        #expect(model.state == .idle)
    }

    @Test func cannotLeaveWhileSignInIsInFlight() async {
        let model = SignupConfirmation(pending: pending)
        #expect(model.canLeave)

        let gate = Gate<ConfirmationCheck>()
        let run = Task { @MainActor in
            await model.continueAfterConfirming { _, _ in await gate.wait() }
        }
        await gate.untilWaiting()

        #expect(model.isChecking)
        #expect(!model.canLeave)

        gate.open(with: .signedIn)
        await run.value
        #expect(model.canLeave)
    }

    @Test func aSecondTapWhileCheckingIsDropped() async {
        let model = SignupConfirmation(pending: pending)
        let gate = Gate<ConfirmationCheck>()
        var calls = 0
        let first = Task { @MainActor in
            await model.continueAfterConfirming { _, _ in
                calls += 1
                return await gate.wait()
            }
        }
        await gate.untilWaiting()

        await model.continueAfterConfirming { _, _ in
            calls += 1
            return .signedIn
        }
        #expect(calls == 1)

        gate.open(with: .notConfirmedYet)
        await first.value
        #expect(model.state == .notConfirmed)
    }

    @Test func aFailureIsShownAndReleasesTheScreen() async {
        let model = SignupConfirmation(pending: pending)
        await model.continueAfterConfirming { _, _ in .failed("Network down") }
        #expect(model.state == .failed("Network down"))
        #expect(model.canLeave)
    }
}

/// The signup screen's flow (#88 review round 2): what the view wires up.
@MainActor
struct SignupFlowTests {
    private func filledFlow() -> SignupFlow {
        let flow = SignupFlow()
        flow.email = "  new@example.com "
        flow.password = "submitted-pass"
        return flow
    }

    @Test func editsAfterSubmittingNeverReachTheSignIn() async {
        let flow = filledFlow()
        var signedUpWith: [String] = []
        await flow.submit { email, password in
            signedUpWith = [email, password]
            return .confirmationRequired
        }
        #expect(signedUpWith == ["new@example.com", "submitted-pass"])
        #expect(flow.phase == .checkInbox)

        flow.email = "other@example.com"
        flow.password = "edited-pass"
        var signedInWith: [String] = []
        await flow.confirmation?.continueAfterConfirming { email, password in
            signedInWith = [email, password]
            return .signedIn
        }
        #expect(signedInWith == ["new@example.com", "submitted-pass"])
    }

    @Test func editsWhileTheSignupIsInFlightAreNotWhatWasSubmitted() async {
        let flow = filledFlow()
        let gate = Gate<SignUpOutcome>()
        var signedUpWith: [String] = []
        let run = Task { @MainActor in
            await flow.submit { email, password in
                signedUpWith = [email, password]
                return await gate.wait()
            }
        }
        await gate.untilWaiting()
        #expect(!flow.canLeave)
        flow.password = "typed-during-request"
        gate.open(with: .confirmationRequired)
        await run.value

        #expect(flow.canLeave)
        #expect(flow.confirmation?.pending.password == "submitted-pass")
    }

    @Test func cannotLeaveWhileTheConfirmationSignInIsInFlight() async {
        let flow = filledFlow()
        await flow.submit { _, _ in .confirmationRequired }
        let gate = Gate<ConfirmationCheck>()
        let run = Task { @MainActor in
            await flow.confirmation?.continueAfterConfirming { _, _ in await gate.wait() }
        }
        await gate.untilWaiting()

        #expect(!flow.canLeave)
        flow.useDifferentEmail()
        #expect(flow.phase == .checkInbox)

        gate.open(with: .notConfirmedYet)
        await run.value
        #expect(flow.canLeave)
        flow.useDifferentEmail()
        #expect(flow.phase == .form)
        #expect(flow.confirmation == nil)
    }

    @Test func aLateResendForTheOldAddressDoesNotShowOnTheNewOne() async throws {
        let flow = filledFlow()
        await flow.submit { _, _ in .confirmationRequired }
        let old = try #require(flow.confirmation)
        let gate = Gate<AuthEmailOutcome>()
        var sentTo: [String] = []
        let resend = Task { @MainActor in
            await old.resend { address in
                sentTo.append(address)
                return await gate.wait()
            }
        }
        await gate.untilWaiting()

        flow.useDifferentEmail()
        flow.email = "second@example.com"
        await flow.submit { _, _ in .confirmationRequired }
        gate.open(with: .rateLimited)
        await resend.value

        #expect(sentTo == ["new@example.com"])
        #expect(flow.confirmation?.pending.email == "second@example.com")
        #expect(flow.confirmation?.resendState == .idle)
    }

    @Test func duplicateAndFailureStayOnTheForm() async {
        let flow = filledFlow()
        await flow.submit { _, _ in .duplicateAccount }
        #expect(flow.duplicate)
        #expect(flow.phase == .form)
        await flow.submit { _, _ in .failed("Network down") }
        #expect(!flow.duplicate)
        #expect(flow.failure == "Network down")
    }
}

@MainActor
struct SignupConfirmationReturnTests {
    private let pending = PendingSignup(email: "new@example.com", password: "submitted-pass")

    @Test func returningBeforeTheLinkStaysQuiet() async {
        let model = SignupConfirmation(pending: pending)
        await model.checkOnReturn { _, _ in .notConfirmedYet }
        #expect(model.state == .idle)
        #expect(model.stepsDone == 1)
        await model.checkOnReturn { _, _ in .failed("Network down") }
        #expect(model.state == .idle)
    }

    @Test func returningAfterTheLinkSignsInAndCompletesTheSteps() async {
        let model = SignupConfirmation(pending: pending)
        var calls = 0
        await model.checkOnReturn { email, password in
            calls += 1
            #expect(email == "new@example.com" && password == "submitted-pass")
            return .signedIn
        }
        #expect(calls == 1)
        #expect(model.stepsDone == 3)
    }

    @Test func resendReportsEachOutcome() async {
        let model = SignupConfirmation(pending: pending)
        await model.resend { _ in .rateLimited }
        #expect(model.resendState == .throttled)
        await model.resend { _ in .sent }
        #expect(model.resendState == .sent)
        await model.resend { _ in .failed("Offline") }
        #expect(model.resendState == .failed("Offline"))
    }
}

/// #88 review round 3: every trigger that can sign someone in must hold the exits
/// before it returns. No `await` sits between each trigger and the checks below,
/// which is exactly the window a tap on Back or Use a different email could use.
@MainActor
struct SignupBusyBeforeReturnTests {
    private func checkInboxFlow() async -> SignupFlow {
        let flow = SignupFlow()
        flow.email = "new@example.com"
        flow.password = "submitted-pass"
        await flow.submit { _, _ in .confirmationRequired }
        return flow
    }

    @Test func comingBackToTheAppHoldsTheExitsAtOnce() async {
        let flow = await checkInboxFlow()
        let gate = Gate<ConfirmationCheck>()
        let run = flow.confirmation?.startReturnCheck { _, _ in await gate.wait() }

        #expect(!flow.canLeave)
        flow.useDifferentEmail()
        #expect(flow.phase == .checkInbox)

        await gate.untilWaiting()
        gate.open(with: .notConfirmedYet)
        await run?.value
        #expect(flow.canLeave)
    }

    @Test func continueHoldsTheExitsAtOnce() async {
        let flow = await checkInboxFlow()
        let gate = Gate<ConfirmationCheck>()
        let run = flow.confirmation?.startContinue { _, _ in await gate.wait() }

        #expect(!flow.canLeave)
        flow.useDifferentEmail()
        #expect(flow.phase == .checkInbox)

        await gate.untilWaiting()
        gate.open(with: .signedIn)
        await run?.value
        #expect(flow.canLeave)
    }

    @Test func createAccountHoldsTheExitsAtOnce() async {
        let flow = SignupFlow()
        flow.email = "new@example.com"
        flow.password = "submitted-pass"
        let gate = Gate<SignUpOutcome>()
        let run = flow.startSubmit { _, _ in await gate.wait() }

        #expect(flow.submitting)
        #expect(!flow.canLeave)

        await gate.untilWaiting()
        gate.open(with: .duplicateAccount)
        await run?.value
        #expect(flow.canLeave)
        #expect(flow.duplicate)
    }
}

/// Run-to-completion forms of the synchronous starters, for the tests above.
extension SignupFlow {
    func submit(signUp: @escaping SignUp) async { await startSubmit(signUp: signUp)?.value }
}

extension SignupConfirmation {
    func continueAfterConfirming(signIn: @escaping SignIn) async {
        await startContinue(signIn: signIn)?.value
    }

    func checkOnReturn(signIn: @escaping SignIn) async {
        await startReturnCheck(signIn: signIn)?.value
    }
}

/// Holds a request open until the test releases it.
@MainActor
private final class Gate<Result: Sendable> {
    private var continuation: CheckedContinuation<Result, Never>?

    func wait() async -> Result {
        await withCheckedContinuation { continuation = $0 }
    }

    func untilWaiting() async {
        while continuation == nil { await Task.yield() }
    }

    func open(with result: Result) {
        continuation?.resume(returning: result)
        continuation = nil
    }
}

/// Sign-in's recovery route for an address that is not confirmed yet (#88 review
/// round 4): the inbox screen is gone after a relaunch, so Resend lives here too.
@MainActor
struct LoginFlowTests {
    @Test func anUnconfirmedAddressOffersResendForThatAddress() async {
        let flow = LoginFlow()
        await flow.startSignIn(email: " new@example.com ", password: "pw-123456") { _, _ in
            .notConfirmedYet
        }?.value

        #expect(flow.unconfirmed?.pending.email == "new@example.com")
        #expect(flow.failure == nil)
        #expect(!flow.signingIn)

        var sentTo: [String] = []
        await flow.unconfirmed?.resend { address in
            sentTo.append(address)
            return .sent
        }
        #expect(sentTo == ["new@example.com"])
        #expect(flow.unconfirmed?.resendState == .sent)
    }

    @Test func aWrongPasswordIsAFailureNotAnUnconfirmedAddress() async {
        let flow = LoginFlow()
        await flow.startSignIn(email: "a@example.com", password: "pw-123456") { _, _ in
            .notConfirmedYet
        }?.value
        await flow.startSignIn(email: "a@example.com", password: "wrong-pass") { _, _ in
            .failed("Invalid login credentials.")
        }?.value

        #expect(flow.unconfirmed == nil)
        #expect(flow.failure == "Invalid login credentials.")
    }

    @Test func retryingTheSameAddressKeepsItsResendResult() async {
        let flow = LoginFlow()
        await flow.startSignIn(email: "a@example.com", password: "pw-123456") { _, _ in .notConfirmedYet }?.value
        await flow.unconfirmed?.resend { _ in .rateLimited }
        await flow.startSignIn(email: "a@example.com", password: "pw-123456") { _, _ in .notConfirmedYet }?.value

        #expect(flow.unconfirmed?.resendState == .throttled)
    }

    @Test func aSecondTapWhileSigningInIsDropped() async {
        let flow = LoginFlow()
        let gate = Gate<ConfirmationCheck>()
        let first = flow.startSignIn(email: "a@example.com", password: "pw-123456") { _, _ in
            await gate.wait()
        }
        #expect(flow.signingIn)
        #expect(flow.startSignIn(email: "a@example.com", password: "pw-123456") { _, _ in .signedIn } == nil)

        await gate.untilWaiting()
        gate.open(with: .signedIn)
        await first?.value
        #expect(!flow.signingIn)
        #expect(flow.unconfirmed == nil)
    }
}
