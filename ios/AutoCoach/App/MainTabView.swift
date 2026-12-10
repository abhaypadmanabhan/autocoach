import SwiftUI

/// Four-tab shell. Each tab owns its **own** `NavigationStack` so a push in one
/// tab never pops when the user switches away.
///
/// The tab bar is flat `Ground` via `.toolbarBackground` — no material, no blur.
/// `.toolbarBackgroundVisibility(.visible, for: .tabBar)` is required; without it
/// UIKit keeps the default translucent bar and the Ground colour never shows.
///
/// **Placeholder tabs are intentional.** Phase 1/2 lanes replace each body; this
/// lane owns only the shell.
struct MainTabView: View {
    let auth: AuthStore
    let api: APIClient

    @State private var showUpload = false
    @State private var libraryRevision = 0
    /// Owned here so Today's "study anyway" route can switch tabs.
    @State private var selection: Int = 0

    var body: some View {
        TabView(selection: $selection) {
            Tab("Today", systemImage: "house", value: 0) {
                NavigationStack {
                    TodayView(auth: auth, api: api) { selection = 1 }
                }
            }
            // Tag 3 rather than renumbering: Library stays 1, which Today's
            // "study anyway" route and this tab's empty state both select.
            Tab("Review", systemImage: "arrow.triangle.2.circlepath", value: 3) {
                NavigationStack {
                    ReviewView(api: api) { selection = 1 }
                }
            }
            Tab("Library", systemImage: "books.vertical", value: 1) {
                NavigationStack {
                    DashboardView(auth: auth, api: api)
                        .id(libraryRevision)
                        .toolbar {
                            ToolbarItem(placement: .topBarTrailing) {
                                Button {
                                    showUpload = true
                                } label: {
                                    Image(systemName: "plus")
                                        .foregroundStyle(ACXColor.ink)
                                }
                                .accessibilityLabel("Add a document")
                            }
                        }
                }
                .sheet(isPresented: $showUpload, onDismiss: {
                    // Registration may have succeeded before a timeout or Close.
                    libraryRevision += 1
                }) {
                    #if DEBUG
                    if ProcessInfo.processInfo.arguments.contains("-uploadHarness") {
                        UploadHarness(sheetOnly: true) { _ in uploadReady() }
                    } else {
                        uploadSheet
                    }
                    #else
                    uploadSheet
                    #endif
                }
            }
            Tab("Profile", systemImage: "person.crop.circle", value: 2) {
                NavigationStack {
                    ProfileView(auth: auth, api: api)
                }
            }
        }
        .tint(ACXColor.accent)
        .toolbarBackground(ACXColor.ground, for: .tabBar)
        .toolbarBackgroundVisibility(.visible, for: .tabBar)
    }

    private var uploadSheet: some View {
        // `AuthStore` already owns the configured client, so the sheet
        // does not need a second one threaded down from `AppRoot`.
        UploadSheet(api: api, supabase: auth.supabase) { _ in uploadReady() }
    }

    private func uploadReady() {
        showUpload = false
    }
}

/// Lightweight stand-in a feature lane replaces wholesale. Kicker + one line,
/// nothing else — deliberately not a partial implementation of the real screen.
struct TabPlaceholder: View {
    let kicker: String
    let line: String

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionLabel(kicker)
            Hairline()
            Text(line)
                .font(ACXFont.body(14))
                .foregroundStyle(ACXColor.muted)
                .padding(.top, 6)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(GroundBackground())
    }
}

#Preview("TabPlaceholder") {
    TabPlaceholder(kicker: "Today", line: "Today's review queue lands here.")
}
