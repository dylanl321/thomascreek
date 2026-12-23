import ImageIO
import SwiftUI

/// "Furniture photos": the per-object crops from objectphotos.json in a saved scan folder.
/// Shows nothing when the scan has none (older scans, or nothing seen clearly).
struct ObjectPhotoStrip: View {
    let folder: URL

    struct Item: Identifiable, @unchecked Sendable {
        let id: String
        let label: String
        let image: UIImage
    }

    @State private var items: [Item] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !items.isEmpty {
                Text("Furniture photos").font(.headline)
                ScrollView(.horizontal, showsIndicators: false) {
                    LazyHStack(alignment: .top, spacing: 10) {
                        ForEach(items) { item in
                            VStack(spacing: 4) {
                                Image(uiImage: item.image)
                                    .resizable()
                                    .scaledToFill()
                                    .frame(width: 110, height: 110)
                                    .clipShape(RoundedRectangle(cornerRadius: 10))
                                Text(item.label).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            }
                            .frame(width: 110)
                        }
                    }
                }
            }
        }
        .task(id: folder) {
            let folder = folder
            items = await Task.detached(priority: .userInitiated) { Self.load(folder) }.value
        }
    }

    /// Reads objectphotos.json and small thumbnails of each crop (never the full JPEG in memory).
    /// Nonisolated: View is main-actor isolated, and this runs in a detached task.
    nonisolated static func load(_ folder: URL) -> [Item] {
        let url = folder.appendingPathComponent(ObjectPhotos.file)
        guard let data = try? Data(contentsOf: url),
              let file = try? PackageFormat.decoder.decode(ObjectPhotosFile.self, from: data) else { return [] }
        let options = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 330,
        ] as CFDictionary
        return file.photos.compactMap { photo in
            let imageURL = folder.appendingPathComponent(photo.file)
            guard let source = CGImageSourceCreateWithURL(imageURL as CFURL, nil),
                  let thumb = CGImageSourceCreateThumbnailAtIndex(source, 0, options) else { return nil }
            return Item(id: photo.id, label: label(photo.category), image: UIImage(cgImage: thumb))
        }
    }

    /// "washerDryer" -> "Washer dryer".
    nonisolated static func label(_ category: String) -> String {
        var words: [String] = []
        var current = ""
        for ch in category {
            if ch.isUppercase, !current.isEmpty {
                words.append(current)
                current = ""
            }
            current.append(ch)
        }
        if !current.isEmpty { words.append(current) }
        let text = words.map { $0.lowercased() }.joined(separator: " ")
        return text.prefix(1).uppercased() + text.dropFirst()
    }
}
