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

        let gate = Gate()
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
        let gate = Gate()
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

/// Holds a sign-in open until the test releases it.
@MainActor
private final class Gate {
    private var continuation: CheckedContinuation<ConfirmationCheck, Never>?

    func wait() async -> ConfirmationCheck {
        await withCheckedContinuation { continuation = $0 }
    }

    func untilWaiting() async {
        while continuation == nil { await Task.yield() }
    }

    func open(with result: ConfirmationCheck) {
        continuation?.resume(returning: result)
        continuation = nil
    }
}
