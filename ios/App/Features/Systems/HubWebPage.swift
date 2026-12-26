import SwiftUI
import SafariServices

/// Signs a browser in to the hub's own status and keys page (/admin, home network only).
/// Either type the code the page shows, or open a one-time link right here on the phone. Admin only.
struct HubWebPageView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var code = ""
    @State private var busy = false
    @State private var message: (String, Bool)?
    @State private var safari: IdentifiedURL?

    private struct Link: Decodable { var url: String; var expiresIn: Int? }
    private struct OK: Decodable { var ok: Bool? }

    private var cleaned: String { code.uppercased().filter { $0.isLetter || $0.isNumber } }

    var body: some View {
        List {
            Section {
                TextField("ABCD-EFGH", text: $code)
                    .font(.title3.monospaced())
                    .textInputAutocapitalization(.characters)
                    .autocorrectionDisabled()
                    .onChange(of: code) { _, v in if v.count > 9 { code = String(v.prefix(9)) } }
                Button { Task { await approve() } } label: {
                    Label("Sign that browser in", systemImage: "checkmark.shield")
                }
                .disabled(cleaned.count != 8 || busy)
            } header: {
                Text("On a computer")
            } footer: {
                Text("On a computer at home, open the hub's address followed by /admin and scan its QR code with this iPhone's camera, or type the code it shows here. The page signs itself in within a couple of seconds. The same box connects an AI app such as Claude: type the code its Thomas Creek sign-in page shows.")
            }
            Section {
                Button { Task { await openHere() } } label: {
                    Label("Open on this phone", systemImage: "safari")
                }
                .disabled(busy)
            } footer: {
                Text("Uses a one-time link that lasts a minute. Safari warns about the hub's certificate the first time; that's expected for a home server.")
            }
            if let m = message {
                Section { Label(m.0, systemImage: m.1 ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").foregroundStyle(m.1 ? Theme.accent : Theme.warn) }
            }
            if busy { Section { ProgressView().frame(maxWidth: .infinity) } }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Hub web page")
        .sheet(item: $safari) { SafariView(url: $0.url).ignoresSafeArea() }
        .task(id: router.hubWebNext) {
            // A "Needs you" line asked for one page of the hub's site: open it straight away.
            guard let next = router.hubWebNext else { return }
            router.hubWebNext = nil
            // Clearing it changes this task's id, which cancels the task: open the page outside it.
            Task { await openHere(next: next) }
        }
    }

    private func approve() async {
        busy = true; defer { busy = false }
        do {
            let _: OK = try await HubClient.shared.post("/v1/admin/web-approve", ["code": cleaned], confirm: "Approve this sign-in")
            message = ("Approved. The page continues by itself now.", true)
            code = ""
        } catch HubClient.HubError.cancelled {
        } catch HubClient.HubError.unreachable {
            message = ("Couldn't reach the hub at home. This only works on home Wi-Fi.", false)
        } catch HubClient.HubError.server(404, let text) {
            // The hub's own answer says the code is unknown; anything else came from somewhere other than the hub.
            message = (text.contains("not valid") ? "That code has expired. Reload the page for a new one." : "The hub didn't answer this (\(text)). Are you on home Wi-Fi?", false)
        } catch {
            message = (error.localizedDescription, false)
        }
    }

    private func openHere(next: String? = nil) async {
        busy = true; defer { busy = false }
        do {
            let body: [String: Any] = next.map { ["next": $0] } ?? [:]
            let l: Link = try await HubClient.shared.post("/v1/admin/web-link", body, confirm: "Open the hub web page")
            guard let url = await HubClient.shared.resolve(l.url) else { message = ("Couldn't reach the hub.", false); return }
            message = nil
            safari = IdentifiedURL(url: url)
        } catch HubClient.HubError.cancelled {
        } catch {
            message = (error.localizedDescription, false)
        }
    }
}

struct HubWebCode: Identifiable {
    var code: String
    var id: String { code }
}

/// Opened from the hub's sign-in page: its QR code, or its button when the page is on this phone
/// (`thomascreek://hubweb?code=…`). Shows which browser is asking, because anybody can send a link. Face ID comes up by
/// itself only when the hub says the page is open on this same phone.
struct HubWebSignInSheet: View {
    @Environment(\.dismiss) private var dismiss
    let code: String
    @State private var asking: WebSignIn?
    @State private var busy = false
    @State private var approved = false
    @State private var problem: String?

    private struct OK: Decodable { var ok: Bool? }

    private var shownCode: String { code.count == 8 ? "\(code.prefix(4))-\(code.suffix(4))" : code }

    var body: some View {
        NavigationStack {
            List {
                if approved {
                    Section {
                        Label("Signed in", systemImage: "checkmark.circle.fill").font(.headline).foregroundStyle(Theme.accent)
                    } footer: {
                        Text(asking?.sameDevice == true ? "Go back to your browser. The page signs itself in."
                                                        : "The page signs itself in within a couple of seconds.")
                    }
                } else if let a = asking {
                    Section {
                        LabeledContent("Browser", value: a.browser)
                        LabeledContent("Device", value: a.sameDevice ? "This device" : (a.device ?? "Not one the hub knows by name"))
                        if !a.sameDevice, let address = a.address { LabeledContent("Address", value: address) }
                        LabeledContent("Code", value: shownCode)
                    } header: {
                        Text("Sign this browser in to the hub?")
                    } footer: {
                        Text(a.sameDevice ? "It gets full access to the hub's web page as you."
                                          : "It gets full access to the hub's web page as you. Only continue if you have that page open in front of you.")
                    }
                    Section {
                        Button { Task { await approve() } } label: { Label("Sign it in", systemImage: "faceid") }.disabled(busy)
                        if !a.sameDevice { Button("That's not me", role: .cancel) { dismiss() } }
                    }
                }
                if let problem {
                    Section { Label(problem, systemImage: "exclamationmark.triangle.fill").foregroundStyle(Theme.warn) }
                    if asking == nil { Section { Button("Try again") { Task { await look() } }.disabled(busy) } }
                }
                if busy { Section { ProgressView().frame(maxWidth: .infinity) } }
            }
            .scrollContentBackground(.hidden).background(Backdrop())
            .navigationTitle("Hub web page")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button(approved ? "Done" : "Close") { dismiss() } } }
        }
        .task { await look() }
    }

    private func look() async {
        busy = true
        do {
            let a: WebSignIn = try await HubClient.shared.get("/v1/admin/web-signin", ["code": code])
            asking = a; problem = nil; busy = false
            if a.sameDevice { await approve() }
        } catch {
            problem = Self.words(error); busy = false
        }
    }

    private func approve() async {
        guard !busy, !approved, let a = asking else { return }
        busy = true; defer { busy = false }
        do {
            let _: OK = try await HubClient.shared.post("/v1/admin/web-approve", ["code": code],
                                                        confirm: "Sign in \(a.browser) to the hub web page")
            approved = true; problem = nil
        } catch HubClient.HubError.cancelled {
        } catch {
            problem = Self.words(error)
        }
    }

    private static func words(_ error: Error) -> String {
        switch error {
        case HubClient.HubError.unreachable: "Couldn't reach the hub. This works on home Wi-Fi or the home VPN."
        case HubClient.HubError.forbidden: "Only an admin of the house can sign a browser in."
        case HubClient.HubError.server(404, let text) where !text.contains("not valid"):
            "The hub didn't answer this. Are you on home Wi-Fi or the home VPN?"
        default: error.localizedDescription
        }
    }
}

struct SafariView: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> SFSafariViewController { SFSafariViewController(url: url) }
    func updateUIViewController(_ vc: SFSafariViewController, context: Context) {}
}
