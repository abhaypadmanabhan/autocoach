import SwiftUI
import UIKit

struct AccountDeletionView: View {
    @Bindable var account: AccountDataController
    @Environment(\.dismiss) private var dismiss
    @FocusState private var editing: Bool

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    Text("Delete account")
                        .font(.title.weight(.semibold))
                    Text("This removes your account, documents, search index and study history. You will be signed out. This cannot be undone.")
                        .font(.body)
                    Text("Type DELETE to confirm.").font(.body)
                    TextField("DELETE", text: $account.confirmation)
                        .font(.body)
                        .textInputAutocapitalization(.characters)
                        .autocorrectionDisabled()
                        .padding(16)
                        .overlay(Rectangle().stroke(ACXColor.ink))
                        .accessibilityLabel("Type DELETE")
                        .focused($editing)
                        .submitLabel(.done)
                        .onSubmit { editing = false }
                        .disabled(account.busy)
                    if let message = account.errorMessage {
                        Text(message).font(.body).foregroundStyle(ACXColor.error)
                    }
                    Button(account.busy ? "Deleting…" : "Delete my account", role: .destructive) {
                        Task { await account.deleteAccount() }
                    }
                    .buttonStyle(GhostButtonStyle())
                    .disabled(!account.canDelete)
                    .opacity(account.canDelete ? 1 : 0.45)
                }
                .foregroundStyle(ACXColor.ink)
                .padding(24)
            }
            .background(GroundBackground())
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.disabled(account.busy)
                }
            }
            .interactiveDismissDisabled(account.busy)
        }
        .onAppear { account.confirmation = "" }
    }
}

struct AccountExportShareSheet: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }
    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}
