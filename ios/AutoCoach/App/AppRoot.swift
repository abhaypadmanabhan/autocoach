import SwiftUI
import Supabase

/// Top-level container. Builds the ``AuthStore`` + ``APIClient`` once on first
/// appearance (in a `.task`, which runs on the main actor — required to
/// construct the `@MainActor`-isolated `AuthStore` under Swift 6 strict
/// concurrency), then routes on auth state.
struct AppRoot: View {
    @State private var auth: AuthStore?
    @State private var api: APIClient?
    @State private var didPurgeExports = false

    static var signInClientOptions: SupabaseClientOptions {
        let configuration = URLSessionConfiguration.default
        configuration.urlCache = nil
        return .init(global: .init(session: URLSession(configuration: configuration)))
    }

    var body: some View {
        Group {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("-uploadHarness") {
                UploadHarness()
            } else {
                configuredBody
            }
            #else
            configuredBody
            #endif
        }
        .task {
            if !didPurgeExports {
                AccountDataController.purgeAbandonedExports()
                didPurgeExports = true
            }
            #if DEBUG
            guard !ProcessInfo.processInfo.arguments.contains("-uploadHarness") else { return }
            #endif
            guard auth == nil, api == nil, AppConfig.isConfigured else { return }
            let supabase = SupabaseClient(
                supabaseURL: AppConfig.supabaseURL!,
                supabaseKey: AppConfig.supabaseKey!,
                options: Self.signInClientOptions
            )
            let auth = AuthStore(supabase: supabase)
            self.auth = auth
            api = APIClient(supabase: supabase, baseURL: AppConfig.backendBaseURL, auth: auth)
        }
    }

    @ViewBuilder
    private var configuredBody: some View {
        if !AppConfig.isConfigured {
            ConfigMissingView()
        } else if let auth, let api {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("-designHarness") {
                DesignHarness(auth: auth, api: api)
            } else {
                RootView(auth: auth, api: api)
            }
            #else
            RootView(auth: auth, api: api)
            #endif
        } else {
            BootView()
        }
    }
}

/// Lets Settings re-enter onboarding without threading the root gate through
/// `MainTabView` → `ProfileView` (neither is in this lane's scope). The root is
/// the only reader of `needsRedo`; Settings is the only writer. A shared
/// singleton so both ends observe the same instance without `.environmentObject`
/// plumbing — which the DEBUG-only `DesignHarness` (off-limits here) wouldn't
/// inject, and which would otherwise crash it on open.
@MainActor
final class OnboardingRedo: ObservableObject {
    @Published var needsRedo = false

    static let shared = OnboardingRedo()
}

/// Root switch on `AuthStore.state` (driven by `authStateChanges`), plus the
/// onboarding gate.
///
/// Four destinations: loading / signedOut / signedIn-needs-onboarding /
/// signedIn. The onboarding branch is resolved by `GET /onboarding`, which is
/// probed once per signed-in session.
///
/// **Failure policy:** a failed probe routes to the app, not to onboarding. A
/// transient network blip must never trap a returning user in a signup flow they
/// already finished. The cost of the opposite default is a user who silently
/// never gets onboarded.
struct RootView: View {
    let auth: AuthStore
    let api: APIClient

    /// Resolution state of the `GET /onboarding` probe.
    private enum Gate: Equatable {
        case probing
        case needsOnboarding
        case ready
    }

    @State private var gate: Gate = .probing
    @ObservedObject private var redo = OnboardingRedo.shared

    var body: some View {
        routingBody
            .onChange(of: redo.needsRedo) { _, requested in
                guard requested else { return }
                // Re-arm the gate so the user re-enters OnboardingFlowView.
                // Reset immediately so a *second* request after they finish is
                // still seen as a value change.
                gate = .needsOnboarding
                redo.needsRedo = false
            }
    }

    @ViewBuilder
    private var routingBody: some View {
        switch auth.state {
        case .loading:
            BootView()
        case .signedOut:
            AuthFlowView(auth: auth)
                // Re-arm the probe so the *next* sign-in re-checks rather than
                // inheriting the previous account's answer.
                .onAppear { gate = .probing }
        case .signedIn:
            if auth.needsAppleAgeConfirmation {
                AppleAgeConfirmationView(auth: auth)
            } else {
                signedInBody
            }
        }
    }

    @ViewBuilder
    private var signedInBody: some View {
        switch gate {
        case .probing:
            BootView()
                .task { await probeOnboarding() }
        case .needsOnboarding:
            OnboardingFlowView(api: api) { gate = .ready }
        case .ready:
            MainTabView(auth: auth, api: api)
        }
    }

    private func probeOnboarding() async {
        do {
            let status: OnboardingResponse = try await api.get("/onboarding")
            gate = status.has_completed ? .ready : .needsOnboarding
        } catch {
            // Fail open — see the failure policy above.
            gate = .ready
        }
    }
}

/// Brief launch / session-resolve screen.
struct BootView: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionLabel("Autocoach")
            Hairline()
            Text("Loading…")
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.muted)
                .padding(.top, 6)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(GroundBackground())
    }
}

/// Shown when `Config.xcconfig` is missing or unresolved (fresh clone without
/// local config). Build still succeeds; this is the runtime floor.
struct ConfigMissingView: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            SectionLabel("Config required")
            Hairline()
            Text("Configuration missing")
                .font(ACXFont.display(26))
                .foregroundStyle(ACXColor.ink)
                .padding(.top, 6)
            Text("Copy ios/Config.xcconfig.template to ios/Config.xcconfig and fill in your Supabase URL + publishable key, then rebuild.")
                .font(ACXFont.body(14))
                .foregroundStyle(ACXColor.muted)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(GroundBackground())
    }
}
