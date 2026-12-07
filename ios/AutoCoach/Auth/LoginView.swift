import SwiftUI
import Supabase

/// Email + password sign-in. One primary CTA (accent + hard shadow), zero radii,
/// cream ground, mono kickers.
///
/// The two callbacks default to no-ops so the existing `AppRoot` call site
/// (`LoginView(auth:)`) keeps compiling; `AuthFlowView` supplies real routes.
struct LoginView: View {
    let auth: AuthStore
    var onForgotPassword: () -> Void = {}
    var onSignUp: () -> Void = {}

    @State private var email: String = ""
    @State private var password: String = ""
    @State private var flow = LoginFlow()
    /// Populated on blur only — never on keystroke. Typing a valid email one
    /// character at a time otherwise means being told it is malformed six times.
    @State private var emailProblem: String?
    @FocusState private var focused: Field?

    private enum Field { case email, password }

    private var isValid: Bool { AuthValidation.isValidLogin(email: email, password: password) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                header
                    .padding(.bottom, 40)

                VStack(alignment: .leading, spacing: 20) {
                    ACXField(label: "Email", text: $email, placeholder: "you@example.com",
                             keyboardType: .emailAddress, textContentType: .emailAddress,
                             isSecure: false, problem: emailProblem)
                        .focused($focused, equals: .email)
                        .submitLabel(.next)
                        .onSubmit { focused = .password }

                    ACXField(label: "Password", text: $password, placeholder: "••••••••",
                             keyboardType: .default, textContentType: .password,
                             isSecure: true, revealToggle: true)
                        .focused($focused, equals: .password)
                        .submitLabel(.go)
                        .onSubmit { submit() }
                }
                .onChange(of: focused) { previous, _ in
                    if previous == .email { emailProblem = AuthValidation.emailProblem(email) }
                }

                if let err = flow.failure {
                    Text(err)
                        .font(ACXFont.body(15))
                        .foregroundStyle(ACXColor.error)
                        .padding(.top, 16)
                        .accessibilityLabel("Error: \(err)")
                }

                if let unconfirmed = flow.unconfirmed {
                    unconfirmedNotice(unconfirmed)
                        .padding(.top, 16)
                }

                Button {
                    submit()
                } label: {
                    Text(flow.signingIn ? "Signing in…" : "Sign in")
                }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(flow.signingIn || !isValid)
                .opacity(isValid ? 1 : 0.45)
                .padding(.top, 28)

                Button("Forgot your password?", action: onForgotPassword)
                    .font(ACXFont.monoBold(13))
                    .kerning(1.0)
                    .foregroundStyle(ACXColor.ink)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .padding(.top, 12)

                Spacer(minLength: 24)

                Hairline()
                Button(action: onSignUp) {
                    Text("NO ACCOUNT YET? → CREATE ONE")
                        .font(ACXFont.bodySemibold(15))
                        .kerning(1.0)
                        .foregroundStyle(ACXColor.ink)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
                .padding(.top, 12)
            }
            .padding(.horizontal, 24)
            .padding(.top, 8)
        }
        .scrollContentBackground(.hidden)
        .background(GroundBackground())
        .onAppear { focused = .email }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionLabel("Sign in")
            Hairline()
            Text("AutoCoach")
                .font(ACXFont.display(34))
                .foregroundStyle(ACXColor.ink)
                .padding(.top, 6)
            Text("Adaptive quizzes from your own documents.")
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.muted)
        }
        .padding(.top, 24)
    }

    /// The recovery route for an address that is not confirmed yet: the inbox
    /// screen is gone after a relaunch, and an expired link's page sends people
    /// here, so Resend has to be reachable from sign-in (#88).
    private func unconfirmedNotice(_ confirmation: SignupConfirmation) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Your email isn't confirmed yet")
                .font(ACXFont.bodySemibold(15))
                .foregroundStyle(ACXColor.ink)
            Text("Open the link we sent to \(confirmation.pending.email), then sign in again.")
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.ink)
                .fixedSize(horizontal: false, vertical: true)
            ResendConfirmationRow(state: confirmation.resendState) {
                Task {
                    await confirmation.resend { address in
                        await auth.resendConfirmation(email: address)
                    }
                }
            }
        }
        .accessibilityElement(children: .contain)
    }

    private func submit() {
        guard isValid else { return }
        focused = nil
        flow.startSignIn(email: email, password: password) { email, password in
            await auth.signInAfterConfirmation(email: email, password: password)
        }
    }
}

/// Brutalist form field — zero radius, ink hairline underline, mono label.
///
/// `revealToggle` renders a mono `SHOW` / `HIDE` word rather than an eye glyph:
/// the glyph is ambiguous (does the open eye mean "currently visible" or "tap to
/// reveal"?) and it is one of the flagged generated-UI tells. The word says which.
///
/// `problem` is rendered by the field but *decided* by the parent, because the
/// house rule is validate-on-blur: a field cannot know when focus left it, so the
/// owning form drives the message and this only draws it.
struct ACXField: View {
    let label: String
    @Binding var text: String
    let placeholder: String
    var keyboardType: UIKeyboardType = .default
    var textContentType: UITextContentType = .name
    var isSecure: Bool = false
    /// Adds the mono SHOW/HIDE control. Only meaningful when `isSecure`.
    var revealToggle: Bool = false
    /// Validation message; shown only once the parent decides the field blurred.
    var problem: String?

    @State private var revealed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text(label)
                    .font(ACXFont.monoBold(11))
                    .kerning(1.2)
                    .foregroundStyle(ACXColor.muted)
                if isSecure && revealToggle {
                    Spacer(minLength: 12)
                    Button(revealed ? "Hide" : "Show") { revealed.toggle() }
                        .font(ACXFont.monoBold(11))
                        .kerning(1.2)
                        .foregroundStyle(ACXColor.ink)
                        .frame(minWidth: 44, minHeight: 44, alignment: .trailing)
                        .accessibilityLabel(revealed ? "Hide password" : "Show password")
                }
            }
            .frame(minHeight: isSecure && revealToggle ? 44 : 0)

            field
                .font(ACXFont.body(16))
                .foregroundStyle(ACXColor.ink)
                .padding(.vertical, 10)
                .frame(minHeight: 44)
                .overlay(alignment: .bottom) {
                    Rectangle()
                        .fill(problem == nil ? ACXColor.surface : ACXColor.error)
                        .frame(height: problem == nil ? 1 : 2)
                }

            if let problem {
                Text(problem)
                    .font(ACXFont.body(15))
                    .foregroundStyle(ACXColor.error)
                    .accessibilityLabel("\(label) error: \(problem)")
            }
        }
    }

    /// Apply `textContentType` on the concrete field types (applying it on a
    /// `Group` of two different field types fails to type-check).
    @ViewBuilder
    private var field: some View {
        if isSecure && !revealed {
            SecureField(placeholder, text: $text)
                .textContentType(textContentType)
        } else if isSecure {
            // Revealed password: a plain TextField, with autocorrect off so iOS
            // does not "fix" the password while it is visible.
            TextField(placeholder, text: $text)
                .textContentType(textContentType)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled(true)
        } else {
            TextField(placeholder, text: $text)
                .keyboardType(keyboardType)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled(true)
                .textContentType(textContentType)
        }
    }
}

#Preview {
    LoginView(auth: AuthStore(
        supabase: SupabaseClient(
            supabaseURL: URL(string: "https://example.supabase.co")!,
            supabaseKey: "demo"
        )
    ))
}
