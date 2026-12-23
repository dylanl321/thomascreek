import CoreGraphics
import Foundation
import ImageIO
import RoomPlan
import simd
import UniformTypeIdentifiers

/// objectphotos.json (schema 3): one crop per RoomPlan object, for designing the dollhouse rooms.
/// See scanner/docs/upload-contract.md.
struct ObjectPhotosFile: Codable {
    var photos: [ObjectPhoto]
}

struct ObjectPhoto: Codable, Hashable, Identifiable {
    /// RoomPlan object UUID.
    var id: String
    var roomIndex: Int
    var category: String
    /// objects/<id>.jpg
    var file: String
    /// photos/photo_007.jpg
    var sourcePhoto: String
    /// [x0, y0, x1, y1] of the crop in source-photo pixels (the unrotated landscape JPEG).
    var box: [Int]
    var score: Double
}

/// Picks the best saved photo of every RoomPlan object and writes a crop of it to objects/<id>.jpg.
///
/// A photo counts for an object when the box center is in front of the camera, at least 6 of the 8 box
/// corners land inside the image, and nothing else RoomPlan knows about (other objects, walls) sits
/// between the camera and the center. Candidates are scored by how much of the image the box fills
/// (best between 15% and 60%), how central it is, whether the camera sees the object's front (local +Z)
/// and how close it is. The crop is the projected box plus 12% padding, turned upright using the camera's
/// roll, at most 1280 px on the long side, JPEG quality 0.85.
///
/// Reads the photos from the package folder, so call it after they were moved in, off the main thread.
enum ObjectPhotos {
    static let file = "objectphotos.json"
    static let folder = "objects"
    static let maxSide = 1280
    static let quality: CGFloat = 0.85
    static let padding: Float = 0.12
    static let minScore: Float = 0.2

    /// Never throws: an object or photo that fails is logged and skipped. Nil when nothing was written.
    static func make(rooms: [CapturedRoom], photos: [PhotoRecord], folder packageFolder: URL) -> ObjectPhotosFile? {
        let cameras = photos.compactMap(Camera.init)
        guard !cameras.isEmpty, rooms.contains(where: { !$0.objects.isEmpty }) else { return nil }
        let occluders = rooms.flatMap(ColorSampler.occluders(for:))

        // 1. Pick the best photo per object from geometry alone.
        var picks: [Pick] = []
        for (roomIndex, room) in rooms.enumerated() {
            for object in room.objects {
                let target = ColorSampler.Target(
                    id: object.identifier.uuidString, kind: "object",
                    category: ColorSampler.categoryName(object.category),
                    transform: object.transform, dimensions: object.dimensions,
                    parentID: nil, roomCenter: .zero)
                var best: Pick?
                for camera in cameras {
                    guard let pick = evaluate(target, roomIndex: roomIndex, camera: camera, occluders: occluders),
                          pick.score >= minScore else { continue }
                    if best == nil || pick.score > best!.score { best = pick }
                }
                if let best { picks.append(best) }
            }
        }
        guard !picks.isEmpty else { return nil }

        // 2. Decode each chosen photo once and cut its crops.
        let outDir = packageFolder.appendingPathComponent(folder, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        } catch {
            print("ObjectPhotos: can't create \(folder)/: \(error)")
            return nil
        }
        var entries: [ObjectPhoto] = []
        let byPhoto = Dictionary(grouping: picks, by: { $0.camera.record.file })
        for file in byPhoto.keys.sorted() {
            guard let group = byPhoto[file] else { continue }
            autoreleasepool {
                let url = packageFolder.appendingPathComponent(file)
                guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
                    print("ObjectPhotos: can't read \(file)")
                    return
                }
                for pick in group {
                    if let entry = crop(pick, from: image, packageFolder: packageFolder) { entries.append(entry) }
                }
            }
        }
        if entries.isEmpty {
            try? FileManager.default.removeItem(at: outDir)
            return nil
        }
        entries.sort { ($0.roomIndex, $0.category, $0.id) < ($1.roomIndex, $1.category, $1.id) }
        return ObjectPhotosFile(photos: entries)
    }

    // MARK: - Scoring

    /// One photo's view of one object; `rect` is in the record's pixel space (imageWidth x imageHeight).
    struct Pick {
        let objectID: String
        let category: String
        let roomIndex: Int
        let camera: Camera
        let rect: CGRect
        let score: Float
    }

    static func evaluate(_ target: ColorSampler.Target, roomIndex: Int, camera: Camera,
                         occluders: [ColorSampler.Occluder]) -> Pick? {
        let m = target.transform
        let center = simd_make_float3(m.columns.3)
        guard let mid = camera.project(center) else { return nil }

        let axes = [simd_make_float3(m.columns.0), simd_make_float3(m.columns.1), simd_make_float3(m.columns.2)]
        let half = target.dimensions / 2
        var inside = 0
        var minU = Float.greatestFiniteMagnitude, minV = Float.greatestFiniteMagnitude
        var maxU = -Float.greatestFiniteMagnitude, maxV = -Float.greatestFiniteMagnitude
        for sx in [Float(-1), 1] {
            for sy in [Float(-1), 1] {
                for sz in [Float(-1), 1] {
                    let corner = center + axes[0] * (sx * half.x) + axes[1] * (sy * half.y) + axes[2] * (sz * half.z)
                    guard let p = camera.project(corner) else { continue }   // behind the camera
                    if p.u >= 0, p.v >= 0, p.u < camera.width, p.v < camera.height { inside += 1 }
                    minU = min(minU, p.u); maxU = max(maxU, p.u)
                    minV = min(minV, p.v); maxV = max(maxV, p.v)
                }
            }
        }
        guard inside >= 6 else { return nil }

        let cameraPosition = simd_make_float3(camera.transform.columns.3)
        guard !ColorSampler.blocked(target, point: center, camera: cameraPosition, occluders: occluders) else { return nil }

        // Projected box, clamped to the image.
        let x0 = max(0, minU), y0 = max(0, minV)
        let x1 = min(camera.width, maxU), y1 = min(camera.height, maxV)
        guard x1 - x0 >= 8, y1 - y0 >= 8 else { return nil }

        // Coverage: share of the image the box fills; full marks between 15% and 60%.
        let coverage = (x1 - x0) * (y1 - y0) / (camera.width * camera.height)
        let coverageScore: Float
        if coverage < 0.15 {
            coverageScore = coverage / 0.15
        } else if coverage <= 0.6 {
            coverageScore = 1
        } else {
            coverageScore = max(0, 1 - (coverage - 0.6) / 0.4)
        }

        // Centrality of the box center in the image.
        let dx = mid.u - camera.width / 2, dy = mid.v - camera.height / 2
        let centrality = max(0, 1 - hypot(dx, dy) / hypot(camera.width / 2, camera.height / 2))

        // Front: the object's +Z side faces the camera (horizontal directions only).
        var front: Float = 0.5
        let facing = simd_float3(axes[2].x, 0, axes[2].z)
        let toCamera = simd_float3(cameraPosition.x - center.x, 0, cameraPosition.z - center.z)
        if simd_length(facing) > 1e-3, simd_length(toCamera) > 1e-3 {
            front = (1 + simd_dot(simd_normalize(facing), simd_normalize(toCamera))) / 2
        }

        // Distance: no penalty up to 1.5 m, then slowly less.
        let distanceScore = 1 / (1 + 0.3 * max(0, mid.depth - 1.5))

        let score = 0.35 * coverageScore + 0.2 * centrality + 0.3 * front + 0.15 * distanceScore
        return Pick(objectID: target.id, category: target.category ?? "object", roomIndex: roomIndex, camera: camera,
                    rect: CGRect(x: CGFloat(x0), y: CGFloat(y0), width: CGFloat(x1 - x0), height: CGFloat(y1 - y0)),
                    score: score)
    }

    // MARK: - Cropping

    static func crop(_ pick: Pick, from image: CGImage, packageFolder: URL) -> ObjectPhoto? {
        let camera = pick.camera
        // The JPEG should be exactly imageWidth x imageHeight; scale just in case it isn't.
        let sx = CGFloat(image.width) / CGFloat(camera.width)
        let sy = CGFloat(image.height) / CGFloat(camera.height)
        let r = pick.rect
        let padX = r.width * CGFloat(padding), padY = r.height * CGFloat(padding)
        let x0 = max(0, ((r.minX - padX) * sx).rounded(.down))
        let y0 = max(0, ((r.minY - padY) * sy).rounded(.down))
        let x1 = min(CGFloat(image.width), ((r.maxX + padX) * sx).rounded(.up))
        let y1 = min(CGFloat(image.height), ((r.maxY + padY) * sy).rounded(.up))
        guard x1 - x0 >= 32, y1 - y0 >= 32,
              let cropped = image.cropping(to: CGRect(x: x0, y: y0, width: x1 - x0, height: y1 - y0)),
              let output = render(cropped, turn: camera.uprightTurn) else {
            print("ObjectPhotos: can't crop \(pick.objectID) from \(camera.record.file)")
            return nil
        }
        let name = "\(folder)/\(pick.objectID).jpg"
        let url = packageFolder.appendingPathComponent(name)
        guard let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else {
            print("ObjectPhotos: can't create \(name)")
            return nil
        }
        let options = [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary
        CGImageDestinationAddImage(dest, output, options)
        guard CGImageDestinationFinalize(dest) else {
            print("ObjectPhotos: can't write \(name)")
            try? FileManager.default.removeItem(at: url)
            return nil
        }
        return ObjectPhoto(id: pick.objectID, roomIndex: pick.roomIndex, category: pick.category, file: name,
                           sourcePhoto: camera.record.file, box: [Int(x0), Int(y0), Int(x1), Int(y1)],
                           score: (Double(pick.score) * 100).rounded() / 100)
    }

    /// Quarter turns that make a crop of the landscape sensor image upright.
    enum Turn {
        case none, clockwise, counterClockwise, half
    }

    /// Scales `image` down to at most `maxSide` and turns it upright.
    static func render(_ image: CGImage, turn: Turn) -> CGImage? {
        let w = image.width, h = image.height
        let scale = min(1, Double(maxSide) / Double(max(w, h)))
        let sw = max(1, Int((Double(w) * scale).rounded()))
        let sh = max(1, Int((Double(h) * scale).rounded()))
        let sideways = turn == .clockwise || turn == .counterClockwise
        let outW = sideways ? sh : sw, outH = sideways ? sw : sh
        guard let space = CGColorSpace(name: CGColorSpace.sRGB),
              let ctx = CGContext(data: nil, width: outW, height: outH, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.interpolationQuality = .high
        // Core Graphics is y-up: a negative angle turns the picture clockwise.
        switch turn {
        case .none:
            break
        case .clockwise:
            ctx.translateBy(x: 0, y: CGFloat(sw))
            ctx.rotate(by: -.pi / 2)
        case .counterClockwise:
            ctx.translateBy(x: CGFloat(sh), y: 0)
            ctx.rotate(by: .pi / 2)
        case .half:
            ctx.translateBy(x: CGFloat(sw), y: CGFloat(sh))
            ctx.rotate(by: .pi)
        }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: sw, height: sh))
        return ctx.makeImage()
    }

    // MARK: - Camera

    /// A saved photo's pinhole camera in full-image pixels (from photos.json, not the small PixelSample).
    struct Camera {
        let record: PhotoRecord
        let transform: simd_float4x4
        let inverse: simd_float4x4
        let width: Float
        let height: Float

        init?(_ record: PhotoRecord) {
            let t = record.transform
            guard t.count == 16, record.imageWidth > 0, record.imageHeight > 0, record.fx > 0, record.fy > 0 else { return nil }
            self.record = record
            transform = simd_float4x4(columns: (
                simd_float4(t[0], t[1], t[2], t[3]),
                simd_float4(t[4], t[5], t[6], t[7]),
                simd_float4(t[8], t[9], t[10], t[11]),
                simd_float4(t[12], t[13], t[14], t[15])))
            inverse = transform.inverse
            width = Float(record.imageWidth)
            height = Float(record.imageHeight)
        }

        /// Like PixelSample.project, but unclamped (corners may fall outside the image) and in full pixels.
        func project(_ p: simd_float3) -> (u: Float, v: Float, depth: Float)? {
            let c = inverse * simd_float4(p.x, p.y, p.z, 1)
            guard c.z < -0.1 else { return nil }
            let depth = -c.z
            return (record.fx * (c.x / depth) + record.cx, record.fy * (-c.y / depth) + record.cy, depth)
        }

        /// Which way world up points in the image (x right, y down) decides the turn: held in portrait, up
        /// is to the left of the landscape sensor image and the crop turns clockwise.
        var uprightTurn: Turn {
            let up = inverse * simd_float4(0, 1, 0, 0)
            let ux = up.x, uy = -up.y
            if abs(ux) > abs(uy) { return ux > 0 ? .counterClockwise : .clockwise }
            return uy <= 0 ? .none : .half
        }
    }
}
