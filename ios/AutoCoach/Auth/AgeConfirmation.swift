import Foundation
import Supabase
import SwiftUI

enum AgeConfirmation {
    static func metadata(at date: Date = Date()) -> [String: AnyJSON] {
        ["age_confirmed_18": .bool(true), "age_confirmed_at": .string(date.ISO8601Format())]
    }
}

/// Apple identifies the account first; the app stays behind this gate until
/// confirmation is stored on that account. Existing confirmed accounts skip it.
struct AppleAgeConfirmationView: View {
    let auth: AuthStore
    @State private var confirmed = false
    @State private var busy = false
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    Text("Confirm your age").font(.title.weight(.semibold))
                    Text("AutoCoach is for people aged 18 and older.").font(.body)
                    Toggle("I am 18 or older", isOn: $confirmed)
                        .tint(ACXColor.accent)
                        .disabled(busy)
                    if let failure { Text(failure).font(.body).foregroundStyle(ACXColor.error) }
                    Button(busy ? "Saving…" : "Continue") {
                        Task {
                            busy = true
                            failure = nil
                            do { try await auth.confirmAppleAge() }
                            catch { failure = "Your confirmation was not saved. Please try again." }
                            busy = false
                        }
                    }
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(!confirmed || busy)
                    .opacity(confirmed && !busy ? 1 : 0.45)
                    Button("Go back") { Task { await auth.signOut() } }
                        .buttonStyle(GhostButtonStyle())
                        .disabled(busy)
                    NavigationLink("Privacy policy") { PrivacyView() }
                        .font(.body).frame(minHeight: 44)
                }
                .foregroundStyle(ACXColor.ink)
                .padding(24)
            }
            .background(GroundBackground())
        }
    }
}
