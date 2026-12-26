import Foundation
import UIKit

/// Everything written into one scan package. Bump `currentSchemaVersion` when the layout changes.
enum PackageFormat {
    /// 2 added `areas` (area markers). 3 added the optional files in scanner/docs/upload-contract.md
    /// (objectphotos.json, voicenotes.json, doorlinks.json). Readers treat a missing field as "none".
    static let currentSchemaVersion = 3
    static let manifestFile = "manifest.json"
    static let photosFile = "photos.json"
    static let colorsFile = "colors.json"
    static let worldMapFile = "worldmap.arworldmap"
    static let structureFile = "structure.json"
    static let structureUSDZFile = "structure.usdz"
    static let thumbnailFile = "thumbnail.png"
    static let photosFolder = "photos"
    static let voiceNotesFile = "voicenotes.json"
    static let voiceFolder = "voice"
    /// Which room each door leads to (Door markers, the Doors list, voice). See ScanMarkers.swift.
    static let doorLinksFile = "doorlinks.json"

    /// Room 1 uses the plain names; extra rooms from "Next room" get a numeric suffix.
    static func capturedRoomFile(index: Int) -> String { index == 0 ? "capturedroom.json" : "capturedroom_\(index + 1).json" }
    static func roomUSDZFile(index: Int) -> String { index == 0 ? "room.usdz" : "room_\(index + 1).usdz" }

    static var encoder: JSONEncoder {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys]
        e.dateEncodingStrategy = .iso8601
        return e
    }

    static var decoder: JSONDecoder {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        return d
    }
}

struct DeviceInfo: Codable, Hashable {
    var model: String
    var identifier: String
    var systemName: String
    var systemVersion: String

    @MainActor static var current: DeviceInfo {
        var info = utsname()
        uname(&info)
        let identifier = withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        let device = UIDevice.current
        return DeviceInfo(model: device.model, identifier: identifier,
                          systemName: device.systemName, systemVersion: device.systemVersion)
    }
}

struct RoomEntry: Codable, Hashable {
    var index: Int
    var name: String
    var description: String
    var capturedRoomFile: String
    var usdzFile: String?
    /// Floor this pass was on, from the phone's height: 0 where the scan started, 1 one up, -1 one down.
    var level: Int?
}

struct Manifest: Codable {
    var schemaVersion: Int
    var app: String
    var appVersion: String
    var id: String
    var roomName: String
    var description: String
    var createdAt: Date
    var device: DeviceInfo
    var units: String
    var coordinateSystem: String
    var rooms: [RoomEntry]
    var structureFile: String?
    var structureUSDZFile: String?
    var photosFile: String
    var photoCount: Int
    var colorsFile: String
    var worldMapFile: String?
    var thumbnailFile: String?
    /// Filled in by a future LLM review pass (see Review/RoomReviewer.swift).
    var reviewFile: String?
    /// Spots marked during the scan ("Mark area"): named parts of a shared space, or "not this room".
    var areas: [AreaMarker]?
    /// objectphotos.json: one photo crop per RoomPlan object (ObjectPhotos.swift).
    var objectPhotosFile: String?
    /// Spoken notes during the scan (voicenotes.json, clips in voice/). Missing means none.
    var voiceNotesFile: String?
    /// "rooms" or "walkthrough" (ScanMode). Missing means "rooms".
    var scanMode: String?
    /// The floor the scan started on: -1 basement, 0 main floor, 1 upstairs. `rooms[].level` counts from it.
    var startFloor: Int?
    /// Ends of stairs, marked by hand or found from the phone's height.
    var stairs: [StairMark]?
    /// `doorlinks.json` when any door has a "leads to".
    var doorLinksFile: String?
    var files: [String]
}

struct PhotoRecord: Codable, Hashable {
    var file: String
    var timestamp: Double
    var roomIndex: Int
    var imageWidth: Int
    var imageHeight: Int
    /// Camera-to-world 4x4, column-major (ARKit `camera.transform`).
    var transform: [Float]
    /// 3x3 pinhole intrinsics in pixels of the full image, column-major (ARKit `camera.intrinsics`).
    var intrinsics: [Float]
    var fx: Float
    var fy: Float
    var cx: Float
    var cy: Float
}

struct PhotosFile: Codable {
    var convention: String
    var photos: [PhotoRecord]
}

struct ColorEntry: Codable, Hashable, Identifiable {
    var id: String
    var kind: String
    var category: String?
    var hex: String?
    var sampleCount: Int
}

struct RoomColors: Codable, Hashable {
    var roomIndex: Int
    var entries: [ColorEntry]
}

struct ColorsFile: Codable {
    var method: String
    var colorSpace: String
    var rooms: [RoomColors]

    var byIdentifier: [String: String] {
        var map: [String: String] = [:]
        for room in rooms { for e in room.entries { if let hex = e.hex { map[e.id] = hex } } }
        return map
    }
}
