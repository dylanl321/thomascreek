import SwiftUI
import WebKit

/// "Send to hub" on a scan: upload, conversion progress, the rooms the hub found and what each door leads to.
struct HubSection: View {
    @EnvironmentObject private var library: RoomLibrary
    @EnvironmentObject private var sync: HubSync
    let scan: ScanSummary

    @State private var showPlan = false
    @State private var editing: EditDoor?
    @State private var doorError: String?

    struct EditDoor: Identifiable {
        var roomIndex: Int
        var door: HubScan.Door
        var roomName: String
        var id: String { door.id }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Thomas Creek hub").font(.headline)
            if !sync.isSetUp {
                Label("Set up the Thomas Creek app on this phone to send scans straight to the hub. Until then, use Share below.",
                      systemImage: "house.circle")
                    .font(.subheadline).foregroundStyle(.secondary)
            } else {
                status
                if let rooms = sync.record(scan)?.scan?.rooms, !rooms.isEmpty { roomList(rooms) }
                Toggle("Send new scans automatically", isOn: Binding(get: { sync.autoSend }, set: { sync.autoSend = $0 }))
                    .font(.subheadline)
            }
        }
        .padding()
        .background(Color(.secondarySystemBackground))
        .clipShape(RoundedRectangle(cornerRadius: 16))
        .sheet(isPresented: $showPlan) { PlanSheet(hubID: sync.record(scan)?.hubID ?? "") }
        .sheet(item: $editing) { e in
            DoorSheet(edit: e, rooms: sync.record(scan)?.scan?.rooms.map(\.name) ?? []) { name in
                Task {
                    do { try await sync.setDoor(scan, roomIndex: e.roomIndex, doorID: e.door.id, leadsTo: name) }
                    catch { doorError = error.localizedDescription }
                }
            }
        }
        .alert("Couldn't save that door", isPresented: Binding(get: { doorError != nil }, set: { if !$0 { doorError = nil } })) {
            Button("OK") { doorError = nil }
        } message: { Text(doorError ?? "") }
        .task {
            if case .converting = sync.state(scan) { await sync.follow(scan) }
        }
    }

    @ViewBuilder private var status: some View {
        switch sync.state(scan) {
        case .idle:
            sendButton("Send to hub", "arrow.up.circle.fill")
        case .uploading(let f):
            VStack(alignment: .leading, spacing: 6) {
                ProgressView(value: f)
                Text(f < 0.99 ? "Sending… \(Int(f * 100))%" : "Checking the scan on the hub…").font(.caption).foregroundStyle(.secondary)
            }
        case .converting:
            HStack(spacing: 8) {
                ProgressView()
                Text("Sent. The hub is turning it into rooms…").font(.subheadline)
            }
        case .ready:
            VStack(alignment: .leading, spacing: 8) {
                Label("On the hub", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                HStack {
                    Button { showPlan = true } label: { Label("Floor plan", systemImage: "square.split.2x2") }
                        .buttonStyle(.bordered)
                    if sync.needsUpdate(scan) { sendButton("Send update", "arrow.triangle.2.circlepath") }
                }
            }
        case .failed(let message):
            VStack(alignment: .leading, spacing: 6) {
                Label(message, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.subheadline)
                sendButton("Try again", "arrow.clockwise")
            }
        }
    }

    private func sendButton(_ title: String, _ icon: String) -> some View {
        Button { sync.send(scan, library: library) } label: {
            Label(title, systemImage: icon).font(.headline).frame(maxWidth: .infinity).padding(.vertical, 8)
        }
        .buttonStyle(.borderedProminent)
        .buttonBorderShape(.capsule)
    }

    private func roomList(_ rooms: [HubScan.Room]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(rooms.count == 1 ? "The hub found 1 room" : "The hub found \(rooms.count) rooms")
                .font(.subheadline.bold())
            ForEach(Array(rooms.enumerated()), id: \.offset) { index, room in
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(room.name).font(.subheadline)
                        Spacer()
                        if room.story != 0 { Text(room.story > 0 ? "Floor +\(room.story)" : "Floor \(room.story)").font(.caption).foregroundStyle(.secondary) }
                        if let a = room.areaM2 { Text(String(format: "%.0f m²", a)).font(.caption).foregroundStyle(.secondary) }
                        if room.stairs > 0 { Image(systemName: "stairs").foregroundStyle(.secondary) }
                    }
                    ForEach(room.doors, id: \.id) { door in
                        Button { editing = EditDoor(roomIndex: door.roomIndex, door: door, roomName: room.name) } label: {
                            HStack {
                                Image(systemName: door.kind == "opening" ? "rectangle.portrait" : "door.left.hand.open")
                                Text(door.leadsTo.map { "Leads to \($0)" } ?? "Door: tap to say where it goes")
                                if door.source == "voice" { Image(systemName: "waveform").font(.caption2) }
                                Spacer()
                                Image(systemName: "chevron.right").font(.caption2)
                            }
                            .font(.caption)
                            .foregroundStyle(door.leadsTo == nil ? Color.accentColor : Color.secondary)
                        }
                    }
                }
                .padding(.vertical, 4)
            }
        }
    }
}

/// Pick another scanned room or type a place ("Basement stairs", "Garage", "Outside").
private struct DoorSheet: View {
    let edit: HubSection.EditDoor
    let rooms: [String]
    let onSave: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""

    var body: some View {
        NavigationStack {
            Form {
                Section("Where does this door from \(edit.roomName) go?") {
                    TextField("Kitchen, Basement stairs, Outside…", text: $name)
                }
                let others = rooms.filter { $0 != edit.roomName }
                if !others.isEmpty {
                    Section("Rooms in this scan") {
                        ForEach(others, id: \.self) { r in Button(r) { name = r } }
                    }
                }
                Section {
                    ForEach(["Outside", "Garage", "Basement stairs", "Upstairs", "Hallway"], id: \.self) { r in Button(r) { name = r } }
                }
            }
            .navigationTitle("Door")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("Save") { onSave(name); dismiss() } }
            }
            .onAppear { name = edit.door.leadsTo ?? "" }
        }
    }
}

/// The hub's 2D floor plan (SVG) in a web view.
private struct PlanSheet: View {
    let hubID: String
    @State private var svg: String?
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Group {
                if let svg { SVGView(svg: svg) }
                else if let error { Text(error).foregroundStyle(.secondary).padding() }
                else { ProgressView() }
            }
            .navigationTitle("Floor plan")
            .navigationBarTitleDisplayMode(.inline)
        }
        .task {
            do { svg = try await HouseLink.planSVG(hubID) } catch { self.error = error.localizedDescription }
        }
    }
}

private struct SVGView: UIViewRepresentable {
    let svg: String
    func makeUIView(context: Context) -> WKWebView {
        let w = WKWebView()
        w.isOpaque = false
        w.backgroundColor = .clear
        w.scrollView.minimumZoomScale = 1
        w.scrollView.maximumZoomScale = 6
        return w
    }
    func updateUIView(_ w: WKWebView, context: Context) {
        let html = "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
            + "<style>body{margin:0;background:#efe9df}svg{width:100%;height:auto}</style>" + svg
        w.loadHTMLString(html, baseURL: nil)
    }
}
