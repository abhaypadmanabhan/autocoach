import SwiftUI
import Supabase

/// Create an account without leaving the app (PRD §5.2).
///
/// Two states matter more than the form itself:
///
/// - **confirmation pending** — the live path: the Supabase project requires
///   email confirmation (#88), so `signUp` returns a user and no session. The
///   app registers no URL scheme, so the link opens the Site URL and never returns
///   a session here. The screen therefore resolves itself: once the link is
///   clicked, Continue signs in with the address and password frozen at
///   submission (``PendingSignup``). It echoes the address in mono, shows the
///   three-step handoff, offers Resend, and always leaves a way out, except
///   while a sign-in is in flight.
/// - **duplicate account** — Supabase hides this behind an empty `identities`
///   array (see `AuthStore.signUp`). Surfacing "Sign in instead" turns a dead end
///   into the one-tap route the user actually wanted.
struct SignupView: View {
    let auth: AuthStore
    var onSignIn: () -> Void = {}

    private enum Phase: Equatable { case form, checkInbox }

    @State private var phase: Phase = .form
    @State private var email: String = ""
    @State private var password: String = ""
    @State private var emailProblem: String?
    @State private var passwordProblem: String?
    @State private var submitting = false
    @State private var duplicate = false
    @State private var failure: String?
    @State private var confirmation: SignupConfirmation?
    @State private var resendState: ResendState = .idle
    @FocusState private var focused: Field?

    private enum Field { case email, password }

    private enum ResendState: Equatable {
        case idle, sending, sent, throttled, failed(String)
    }

    private var isValid: Bool { AuthValidation.isValidSignup(email: email, password: password) }

    /// A signup or a post-confirmation sign-in is in flight. Leaving now would let
    /// a late response sign in an account the user walked away from, so every exit
    /// (system back, swipe-back, the in-screen links) is held until it returns.
    private var isBusy: Bool { submitting || confirmation?.isChecking == true }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                switch phase {
                case .form:       form
                case .checkInbox: checkInbox
                }
            }
            .padding(.horizontal, 24)
            .padding(.top, 8)
            .padding(.bottom, 32)
        }
        .scrollContentBackground(.hidden)
        .background(GroundBackground())
        // Hiding the back button also disables the swipe-back gesture.
        .navigationBarBackButtonHidden(isBusy)
        .onAppear { if phase == .form { focused = .email } }
    }

    // MARK: - Form

    private var form: some View {
        VStack(alignment: .leading, spacing: 0) {
            header(kicker: "Create account",
                   title: "Create your account",
                   subtitle: "Upload a document, get questions that adapt to what you miss.")
                .padding(.bottom, 40)

            VStack(alignment: .leading, spacing: 20) {
                ACXField(label: "Email", text: $email, placeholder: "you@example.com",
                         keyboardType: .emailAddress, textContentType: .emailAddress,
                         isSecure: false, problem: emailProblem)
                    .focused($focused, equals: .email)
                    .submitLabel(.next)
                    .onSubmit { focused = .password }

                ACXField(label: "Password", text: $password, placeholder: "AT LEAST 8 CHARACTERS",
                         keyboardType: .default, textContentType: .newPassword,
                         isSecure: true, revealToggle: true, problem: passwordProblem)
                    .focused($focused, equals: .password)
                    .submitLabel(.go)
                    .onSubmit { Task { await submit() } }
            }
            // Validate on blur, never on keystroke: the parent owns focus, so it
            // owns the moment a field is "finished".
            .onChange(of: focused) { previous, _ in
                switch previous {
                case .email:    emailProblem = AuthValidation.emailProblem(email)
                case .password: passwordProblem = AuthValidation.passwordProblem(password)
                case nil:       break
                }
            }

            if duplicate { duplicateBlock.padding(.top, 24) }

            if let failure {
                Text(failure)
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.error)
                    .padding(.top, 16)
                    .accessibilityLabel("Error: \(failure)")
            }

            Button {
                Task { await submit() }
            } label: {
                Text(submitting ? "Creating…" : "Create account")
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(submitting || !isValid)
            .opacity(isValid ? 1 : 0.45)
            .padding(.top, 28)

            Button(action: onSignIn) {
                Text("ALREADY HAVE AN ACCOUNT? → SIGN IN")
                    .font(ACXFont.bodySemibold(15))
                    .kerning(1.0)
                    .foregroundStyle(ACXColor.ink)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .disabled(isBusy)
            .padding(.top, 12)
        }
    }

    /// Duplicate account — a route, not an error string.
    private var duplicateBlock: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("That email already has an account.")
                .font(ACXFont.bodySemibold(15))
                .kerning(0.8)
                .foregroundStyle(ACXColor.ink)
            Button("Sign in instead", action: onSignIn)
                .buttonStyle(GhostButtonStyle())
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(Rectangle().stroke(ACXColor.ink, lineWidth: 2))
        .accessibilityElement(children: .contain)
    }

    // MARK: - Confirmation pending

    private var checkInbox: some View {
        VStack(alignment: .leading, spacing: 0) {
            header(kicker: "Check your inbox",
                   title: "Confirm your email",
                   subtitle: "We sent a confirmation link to:")
                .padding(.bottom, 24)

            Text(confirmation?.pending.email ?? "")
                .font(ACXFont.monoBold(16))
                .foregroundStyle(ACXColor.ink)
                .textSelection(.enabled)
                .padding(14)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overlay(Rectangle().stroke(ACXColor.surface, lineWidth: 1))

            ConfirmationSteps()
                .padding(.top, 24)

            continueRow
                .padding(.top, 24)

            resendRow
                .padding(.top, 28)

            Hairline()
                .padding(.top, 28)

            // The escape hatch. Without it this screen is a trap for anyone who
            // mistyped their address or already had an account. Held while a
            // sign-in is in flight (see `isBusy`).
            VStack(alignment: .leading, spacing: 8) {
                Button("Use a different email") {
                    phase = .form
                    confirmation = nil
                    resendState = .idle
                    focused = .email
                }
                .buttonStyle(GhostButtonStyle())
                .disabled(isBusy)

                Button(action: onSignIn) {
                    Text("← BACK TO SIGN IN")
                        .font(ACXFont.bodySemibold(15))
                        .kerning(1.0)
                        .foregroundStyle(ACXColor.ink)
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .disabled(isBusy)
            }
            .padding(.top, 20)
        }
    }

    /// The one primary action: resolves the screen once the link is clicked.
    private var continueRow: some View {
        let state = confirmation?.state ?? .idle
        return VStack(alignment: .leading, spacing: 12) {
            Button {
                Task { await continueAfterConfirming() }
            } label: {
                Text(state == .checking ? "Checking…" : "I've confirmed, continue")
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(state == .checking)

            switch state {
            case .idle, .checking:
                EmptyView()
            case .notConfirmed:
                Text("Not confirmed yet. Open the link in the email, then try again.")
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
            case .failed(let message):
                Text(message)
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.error)
                    .accessibilityLabel("Error: \(message)")
            }
        }
    }

    private var resendRow: some View {
        VStack(alignment: .leading, spacing: 12) {
            Button(resendState == .sending ? "Sending…" : "Resend confirmation") {
                Task { await resend() }
            }
            .buttonStyle(GhostButtonStyle())
            .disabled(resendState == .sending)

            switch resendState {
            case .idle, .sending:
                EmptyView()
            case .sent:
                Text("Sent — check your inbox and spam folder.")
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.ink)
            case .throttled:
                Text("Too many requests — wait a minute, then try again.")
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.ink)
            case .failed(let message):
                Text(message)
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.error)
                    .accessibilityLabel("Error: \(message)")
            }
        }
    }

    private func header(kicker: String, title: String, subtitle: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionLabel(kicker)
            Hairline()
            Text(title)
                .font(ACXFont.display(30))
                .foregroundStyle(ACXColor.ink)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 6)
            Text(subtitle)
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.top, 24)
    }

    // MARK: - Actions

    private func submit() async {
        guard !submitting, isValid else { return }
        focused = nil
        submitting = true
        duplicate = false
        failure = nil
        // Freeze what is submitted: the fields stay editable while the request runs.
        let pending = PendingSignup(email: AuthValidation.normalized(email), password: password)

        switch await auth.signUp(email: pending.email, password: pending.password) {
        case .signedIn:
            // `AuthStore.state` flipped; the root router takes it from here.
            break
        case .confirmationRequired:
            confirmation = SignupConfirmation(pending: pending)
            resendState = .idle
            phase = .checkInbox
        case .duplicateAccount:
            duplicate = true
        case .failed(let message):
            failure = message
        }
        submitting = false
    }

    private func continueAfterConfirming() async {
        await confirmation?.continueAfterConfirming { email, password in
            await auth.signInAfterConfirmation(email: email, password: password)
        }
    }

    private func resend() async {
        guard resendState != .sending else { return }
        guard let address = confirmation?.pending.email else { return }
        resendState = .sending
        switch await auth.resendConfirmation(email: address) {
        case .sent:        resendState = .sent
        case .rateLimited: resendState = .throttled
        case .failed(let message): resendState = .failed(message)
        }
    }
}

/// The email handoff as one joined sequence: what is done, what to do now, what
/// comes after. The line between the marks makes it read as one path, and the
/// count says how far along it is.
private struct ConfirmationSteps: View {
    private static let steps: [(label: String, done: Bool)] = [
        ("Account created", true),
        ("Open the link in the email we sent", false),
        ("Come back here and tap Continue", false),
    ]
    private static let doneCount = steps.filter(\.done).count

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text("Finish signing up")
                    .font(ACXFont.bodyMedium(15))
                    .foregroundStyle(ACXColor.muted)
                Spacer(minLength: 8)
                Text("\(Self.doneCount)/\(Self.steps.count)")
                    .font(ACXFont.monoBold(13))
                    .monospacedDigit()
                    .foregroundStyle(ACXColor.ink)
            }
            .padding(.bottom, 12)

            ForEach(Array(Self.steps.enumerated()), id: \.offset) { index, step in
                row(step, isLast: index == Self.steps.count - 1)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(
            "Finish signing up, \(Self.doneCount) of \(Self.steps.count) done. "
            + Self.steps.enumerated()
                .map { "Step \($0.offset + 1), \($0.element.label), \($0.element.done ? "done" : "not done yet")." }
                .joined(separator: " "))
    }

    private func row(_ step: (label: String, done: Bool), isLast: Bool) -> some View {
        HStack(alignment: .top, spacing: 12) {
            // Mark plus the connector down to the next mark.
            VStack(spacing: 0) {
                StatusMark(step.done ? .ready : .pending)
                    .padding(.top, 6)
                if !isLast {
                    Rectangle()
                        .fill(ACXColor.ink)
                        .frame(width: 1)
                        .frame(maxHeight: .infinity)
                        .padding(.top, 4)
                }
            }
            .frame(width: 8)

            Text(step.label)
                .font(ACXFont.body(15))
                .foregroundStyle(step.done ? ACXColor.muted : ACXColor.ink)
                .strikethrough(step.done, color: ACXColor.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.bottom, isLast ? 0 : 14)
            Spacer(minLength: 0)
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

#Preview {
    SignupView(auth: AuthStore(
        supabase: SupabaseClient(
            supabaseURL: URL(string: "https://example.supabase.co")!,
            supabaseKey: "demo"
        )
    ))
}
