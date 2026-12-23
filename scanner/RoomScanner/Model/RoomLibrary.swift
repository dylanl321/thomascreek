import Foundation

/// One saved scan, as listed on the home screen.
struct ScanSummary: Identifiable, Hashable {
    var id: String
    var folder: URL
    var name: String
    var description: String
    var createdAt: Date
    var roomCount: Int
    var photoCount: Int
    var thumbnailURL: URL?
    var zipURL: URL?
}

/// Scans live in Documents/Rooms/<id>/ (unzipped) and Documents/Exports/<id>.zip.
/// Documents is shared with the Files app (UIFileSharingEnabled + LSSupportsOpeningDocumentsInPlace).
final class RoomLibrary: ObservableObject {
    @Published private(set) var scans: [ScanSummary] = []

    let documents: URL
    var roomsDir: URL { documents.appendingPathComponent("Rooms", isDirectory: true) }
    var exportsDir: URL { documents.appendingPathComponent("Exports", isDirectory: true) }

    init() {
        documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: roomsDir, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: exportsDir, withIntermediateDirectories: true)
        reload()
    }

    func reload() {
        let fm = FileManager.default
        let folders = (try? fm.contentsOfDirectory(at: roomsDir, includingPropertiesForKeys: nil)) ?? []
        scans = folders.compactMap(summary(for:)).sorted { $0.createdAt > $1.createdAt }
    }

    func summary(for folder: URL) -> ScanSummary? {
        let url = folder.appendingPathComponent(PackageFormat.manifestFile)
        guard let data = try? Data(contentsOf: url),
              let manifest = try? PackageFormat.decoder.decode(Manifest.self, from: data) else { return nil }
        let id = folder.lastPathComponent
        let thumb = manifest.thumbnailFile.map { folder.appendingPathComponent($0) }
        let zip = exportsDir.appendingPathComponent("\(id).zip")
        return ScanSummary(id: id, folder: folder, name: manifest.roomName, description: manifest.description,
                           createdAt: manifest.createdAt, roomCount: manifest.rooms.count,
                           photoCount: manifest.photoCount, thumbnailURL: thumb,
                           zipURL: FileManager.default.fileExists(atPath: zip.path) ? zip : nil)
    }

    /// Makes the zip again (it was deleted in Files, or the disk was full when the scan was saved).
    func rebuildZip(_ scan: ScanSummary) throws -> URL {
        let zip = exportsDir.appendingPathComponent("\(scan.id).zip")
        try PackageWriter.zipFolder(scan.folder, to: zip)
        reload()
        return zip
    }

    func delete(_ scan: ScanSummary) {
        delete([scan])
    }

    /// Deletes several scans, then reloads once (deleting by list index one at a time shifts the indexes).
    func delete(_ scans: [ScanSummary]) {
        for scan in scans {
            try? FileManager.default.removeItem(at: scan.folder)
            try? FileManager.default.removeItem(at: exportsDir.appendingPathComponent("\(scan.id).zip"))
        }
        reload()
    }

    /// Fixes a room name the one-line description got wrong, and the description itself.
    /// Only `roomName`, `description` and the first room entry change; the folder id stays, so the
    /// Mac tools still find the scan. The zip is written again so a shared copy has the new name.
    func rename(_ scan: ScanSummary, name: String, description: String) async throws -> ScanSummary {
        let url = scan.folder.appendingPathComponent(PackageFormat.manifestFile)
        var manifest = try PackageFormat.decoder.decode(Manifest.self, from: Data(contentsOf: url))
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let newName = trimmed.isEmpty ? manifest.roomName : String(trimmed.prefix(40))
        let newDescription = description.trimmingCharacters(in: .whitespacesAndNewlines)
        manifest.roomName = newName
        manifest.description = newDescription
        if !manifest.rooms.isEmpty {
            manifest.rooms[0].name = newName
            manifest.rooms[0].description = newDescription
        }
        try PackageFormat.encoder.encode(manifest).write(to: url, options: .atomic)
        let folder = scan.folder
        let zip = exportsDir.appendingPathComponent("\(scan.id).zip")
        try await Task.detached(priority: .userInitiated) { try PackageWriter.zipFolder(folder, to: zip) }.value
        await MainActor.run { reload() }
        return summary(for: folder) ?? scan
    }

    /// Bytes used by one scan (unzipped folder plus its zip).
    func size(of scan: ScanSummary) -> Int64 {
        Self.directorySize(scan.folder) + Self.fileSize(exportsDir.appendingPathComponent("\(scan.id).zip"))
    }

    /// Bytes used by every scan.
    var totalSize: Int64 { Self.directorySize(roomsDir) + Self.directorySize(exportsDir) }

    static func fileSize(_ url: URL) -> Int64 {
        Int64((try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
    }

    static func directorySize(_ folder: URL) -> Int64 {
        guard let e = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: [.fileSizeKey, .isRegularFileKey]) else { return 0 }
        var total: Int64 = 0
        for case let url as URL in e {
            let values = try? url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
            if values?.isRegularFile == true { total += Int64(values?.fileSize ?? 0) }
        }
        return total
    }

    /// "Guest bath, through the door on the left wall of the bedroom" -> "Guest Bath".
    static func roomName(from text: String) -> String {
        var name = text.trimmingCharacters(in: .whitespacesAndNewlines)
        for separator in [",", ".", ";", ":", " - ", " — ", "\n"] {
            if let r = name.range(of: separator) { name = String(name[..<r.lowerBound]) }
        }
        for word in [" through ", " off ", " next to ", " behind ", " connect", " by ", " via ", " from ", " past ", " across ", " beside "] {
            if let r = name.range(of: word, options: .caseInsensitive) { name = String(name[..<r.lowerBound]) }
        }
        let prefixes = ["the next room is the ", "next room is the ", "next room is ", "this room is the ",
                        "this is the ", "this is ", "now the ", "the "]
        for prefix in prefixes where name.lowercased().hasPrefix(prefix) {
            name = String(name.dropFirst(prefix.count))
            break
        }
        name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if name.isEmpty { return "Room" }
        return String(titleCased(name).prefix(40))
    }

    /// "tv room" -> "Tv Room" with `capitalized`; this keeps words already typed in capitals ("TV Room").
    static func titleCased(_ text: String) -> String {
        text.split(separator: " ", omittingEmptySubsequences: true).map { word -> String in
            if word.contains(where: { $0.isUppercase }) { return String(word) }
            return word.prefix(1).uppercased() + word.dropFirst()
        }.joined(separator: " ")
    }

    static func folderName(for name: String, date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd-HHmmss"
        let slug = name.lowercased().map { $0.isLetter || $0.isNumber ? $0 : "-" }
        let compact = String(slug).split(separator: "-").joined(separator: "-")
        return "\(f.string(from: date))-\(compact.isEmpty ? "room" : compact)"
    }
}
