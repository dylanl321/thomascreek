import Foundation
import XCTest
@testable import HubBodies

/// The media pipeline map's bodies, written from the shared contract (project files api/media-pipeline-contract.md)
/// until the hub's own captured fixtures land. These pin the forgiving parts: a bad row is skipped, years and counts
/// may come as text, history comes in a short and a long form.
final class PipelineBodyTests: XCTestCase {
    private let decoder: JSONDecoder = { let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase; return d }()

    private let map = """
    {"at": 1798026000, "version": "a1", "checked_at": 1798026000, "status": "stuck",
     "headline": "127 downloads stopped: the seedbox is full",
     "counts": {"moving": 3, "stuck": 127, "done_24h": 12},
     "steps": [
      {"id": "ask", "name": "Asked for", "status": "ok", "counts": {"waiting": 2}},
      {"id": "fetch", "name": "Downloading", "status": "stuck", "headline": "Seedbox full (1770 of 1770 GB)",
       "counts": {"waiting": 127, "moving": 3, "done_24h": 12}, "meter": {"used": 1770, "total": 1770, "unit": "GB"},
       "service": {"id": "seedbox", "name": "Seedbox", "status": "ok", "detail": "qBittorrent 5"},
       "rate": {"bytes_per_s": 85000000}, "issues": ["seedbox-quota"]},
      {"name": "no id, skipped"},
      {"id": "bring", "status": "unknown"}
     ],
     "issues": [
      {"id": "seedbox-quota", "step": "fetch", "status": "stuck", "severity": "bad", "title": "The seedbox is full",
       "why": "Finished torrents are never removed.", "since": "1797990000", "count": 127,
       "titles": ["Wicker"], "title_keys": ["radarr:1195803"], "evidence": ["quota 1770/1770 GiB"],
       "fixes": [{"id": "seedbox_cleanup", "label": "Remove finished torrents", "risk": "asks", "confirm": "Removes 140."},
                 {"label": "no id, skipped"}]}
     ],
     "titles": [
      {"key": "radarr:1195803", "name": "Wicker", "kind": "movie", "year": "2026", "poster": "/v1/art/x",
       "step": "fetch", "status": "stuck", "note": "Quota exceeded", "since": 1797990000, "progress": 42,
       "eta_s": 600, "size_bytes": 4000000000, "requested_by": "Dylan", "issue": "seedbox-quota"},
      {"name": "no key, skipped"}
     ],
     "history": [
      {"at": 1798000000, "steps": {"fetch": "stuck", "bring": "ok"}},
      {"at": 1798000600, "steps": {"fetch": {"status": "slow", "moving": 1, "stuck": 0}}}
     ]}
    """

    func testMapDecodesAndSkipsBadRows() throws {
        let m = try decoder.decode(PipelineMap.self, from: Data(map.utf8))
        XCTAssertEqual(m.status, "stuck")
        XCTAssertEqual(m.counts?.done24h, 12)
        XCTAssertEqual(m.steps.map(\.id), ["ask", "fetch", "bring"])
        let fetch = try XCTUnwrap(m.steps.first { $0.id == "fetch" })
        XCTAssertEqual(fetch.meter?.fraction, 1)
        XCTAssertEqual(fetch.rate?.bytesPerS, 85_000_000)
        XCTAssertEqual(fetch.service?.name, "Seedbox")
        XCTAssertEqual(fetch.counts?.done24h, 12)
        XCTAssertEqual(m.issues.first?.since, 1_797_990_000)
        XCTAssertEqual(m.issues.first?.fixes.map(\.id), ["seedbox_cleanup"])
        XCTAssertEqual(m.issues.first?.fixes.first?.asksFirst, true)
        XCTAssertEqual(m.issues.first?.titleKeys, ["radarr:1195803"])
        XCTAssertEqual(m.titles.count, 1)
        XCTAssertEqual(m.titles.first?.year, 2026)
        XCTAssertEqual(m.titles.first?.progress ?? 0, 0.42, accuracy: 0.0001)
        XCTAssertEqual(m.titles.first?.requestedBy, "Dylan")
        XCTAssertEqual(m.history.map { $0.steps["fetch"] }, ["stuck", "slow"])
    }

    func testAnEmptyMapStillDecodes() throws {
        let m = try decoder.decode(PipelineMap.self, from: Data("{}".utf8))
        XCTAssertTrue(m.steps.isEmpty && m.issues.isEmpty && m.titles.isEmpty)
    }

    func testJourneyAndFixReply() throws {
        let j = try decoder.decode(PipelineJourney.self, from: Data("""
        {"key": "radarr:1", "name": "Wicker", "step": "fetch", "status": "stuck",
         "journey": [{"step": "ask", "status": "ok", "at": 1797900000, "note": "Dylan asked"}, {"status": "no step"}],
         "fixes": [{"id": "search_again", "label": "Search again", "risk": "safe"}]}
        """.utf8))
        XCTAssertEqual(j.journey.map(\.step), ["ask"])
        XCTAssertEqual(j.fixes.first?.asksFirst, false)
        let r = try decoder.decode(PipelineFixReply.self, from: Data(#"{"ok": true, "message": "Done", "run": 7}"#.utf8))
        XCTAssertEqual(r.run, "7")
        XCTAssertTrue(r.finished)
        let p = try decoder.decode(PipelineFixReply.self, from: Data("""
        {"ok": true, "state": "needs_confirm", "token": "t1", "confirm": "Removes 2 torrents.",
         "preview": {"summary": "2 torrents, 12 GB", "count": 2, "bytes": 12000000000,
                     "items": [{"name": "Wicker", "detail": "6 GB"}, {"name": "The Odyssey"}]},
         "steps": [{"text": "Asked the seedbox", "state": "done", "at": 1798034222.7}]}
        """.utf8))
        XCTAssertEqual(p.preview?.items.count, 2)
        XCTAssertEqual(p.token, "t1")
        XCTAssertFalse(p.finished)
        XCTAssertEqual(p.steps.first?.state, "done")
    }
}
