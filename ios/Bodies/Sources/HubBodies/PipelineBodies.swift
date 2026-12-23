import Foundation

// MARK: - Media pipeline map (GET /v1/admin/pipeline, /v1/admin/pipeline/title/{key}, POST /v1/admin/pipeline/fix)
//
// The shared words live in the project's api/media-pipeline-contract.md: seven steps (ask, find, fetch, bring, file,
// library, watch) and five status words (ok, slow, stuck, off, unknown). The hub sends the names and sentences; the
// app shows them as they come and only picks colours and icons. Every field but a step's id and status is optional,
// and each list decodes row by row, so one odd row never blanks the map.

/// The whole river: how each step is doing, what's wrong, which titles are where, and the last day of health.
struct PipelineMap: Decodable, Hashable {
    var at: Double?
    var version: String?
    var checkedAt: Double?
    var status: String?
    var headline: String?
    var counts: PipelineStep.Counts?
    var steps: [PipelineStep]
    var issues: [PipelineIssue]
    var titles: [PipelineTitle]
    var history: [PipelineHistoryPoint]

    enum CodingKeys: String, CodingKey { case at, version, checkedAt, status, headline, counts, steps, issues, titles, history }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = Loose.number(c, .at)
        version = try? c.decodeIfPresent(String.self, forKey: .version)
        checkedAt = Loose.number(c, .checkedAt)
        counts = try? c.decodeIfPresent(PipelineStep.Counts.self, forKey: .counts)
        status = try? c.decodeIfPresent(String.self, forKey: .status)
        headline = try? c.decodeIfPresent(String.self, forKey: .headline)
        steps = Loose.rows(c, .steps)
        issues = Loose.rows(c, .issues)
        titles = Loose.rows(c, .titles)
        history = Loose.rows(c, .history)
    }

    init(at: Double? = nil, status: String? = nil, headline: String? = nil, steps: [PipelineStep] = [],
         issues: [PipelineIssue] = [], titles: [PipelineTitle] = [], history: [PipelineHistoryPoint] = []) {
        self.at = at; self.status = status; self.headline = headline; self.steps = steps
        self.issues = issues; self.titles = titles; self.history = history
    }
}

struct PipelineStep: Decodable, Hashable, Identifiable {
    var id: String
    var name: String?
    var status: String
    var headline: String?
    var counts: Counts?
    var meter: Meter?
    var service: Service?
    var rate: Rate?
    var checkedAt: Double?
    var issues: [String]

    /// The app or account behind the step (Radarr, the seedbox, SeedSync, Plex).
    struct Service: Decodable, Hashable {
        var id: String?; var name: String?; var status: String?; var detail: String?
    }
    struct Rate: Decodable, Hashable {
        var bytesPerS: Double?
        enum CodingKeys: String, CodingKey { case bytesPerS }
        init(from decoder: Decoder) throws {
            bytesPerS = Loose.number(try decoder.container(keyedBy: CodingKeys.self), .bytesPerS)
        }
    }

    struct Counts: Decodable, Hashable {
        var waiting: Int?; var moving: Int?; var stuck: Int?; var done24h: Int?
        enum CodingKeys: String, CodingKey { case waiting, moving, stuck; case done24h = "done24H" }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            waiting = Loose.number(c, .waiting).map { Int($0) }
            stuck = Loose.number(c, .stuck).map { Int($0) }
            moving = Loose.number(c, .moving).map { Int($0) }
            done24h = Loose.number(c, .done24h).map { Int($0) }
        }
    }
    struct Meter: Decodable, Hashable {
        var used: Double?; var total: Double?; var unit: String?
        enum CodingKeys: String, CodingKey { case used, total, unit }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            used = Loose.number(c, .used); total = Loose.number(c, .total)
            unit = try? c.decodeIfPresent(String.self, forKey: .unit)
        }
        /// 0...1, or nil when the hub didn't send both numbers.
        var fraction: Double? {
            guard let used, let total, total > 0 else { return nil }
            return min(max(used / total, 0), 1)
        }
    }

    enum CodingKeys: String, CodingKey { case id, name, status, headline, counts, meter, service, rate, checkedAt, issues }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        status = (try? c.decode(String.self, forKey: .status)) ?? "unknown"
        name = try? c.decodeIfPresent(String.self, forKey: .name)
        headline = try? c.decodeIfPresent(String.self, forKey: .headline)
        counts = try? c.decodeIfPresent(Counts.self, forKey: .counts)
        meter = try? c.decodeIfPresent(Meter.self, forKey: .meter)
        service = try? c.decodeIfPresent(Service.self, forKey: .service)
        rate = try? c.decodeIfPresent(Rate.self, forKey: .rate)
        checkedAt = Loose.number(c, .checkedAt)
        issues = (try? c.decodeIfPresent([String].self, forKey: .issues)) ?? []
    }
}

struct PipelineIssue: Decodable, Hashable, Identifiable {
    var id: String
    var step: String?
    var status: String?
    var title: String?
    var why: String?
    var since: Double?
    var count: Int?
    var severity: String?
    var titles: [String]
    var titleKeys: [String]
    var evidence: [String]
    var fixes: [PipelineFix]

    enum CodingKeys: String, CodingKey { case id, step, status, title, why, since, count, severity, titles, titleKeys, evidence, fixes }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        step = try? c.decodeIfPresent(String.self, forKey: .step)
        status = try? c.decodeIfPresent(String.self, forKey: .status)
        title = try? c.decodeIfPresent(String.self, forKey: .title)
        why = try? c.decodeIfPresent(String.self, forKey: .why)
        since = Loose.number(c, .since)
        count = Loose.number(c, .count).map { Int($0) }
        severity = try? c.decodeIfPresent(String.self, forKey: .severity)
        titles = (try? c.decodeIfPresent([String].self, forKey: .titles)) ?? []
        titleKeys = (try? c.decodeIfPresent([String].self, forKey: .titleKeys)) ?? []
        evidence = (try? c.decodeIfPresent([String].self, forKey: .evidence)) ?? []
        fixes = Loose.rows(c, .fixes)
    }
}

/// A button that mends something. `risk` "safe" runs on a tap; "asks" and "danger" show `confirm` first.
struct PipelineFix: Decodable, Hashable, Identifiable {
    var id: String
    var label: String?
    var risk: String?
    var confirm: String?
    /// The hub runs this one by itself when it sees the problem.
    var auto: Bool?
    var asksFirst: Bool { risk == "asks" || risk == "danger" }

    enum CodingKeys: String, CodingKey { case id, label, risk, confirm, auto }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = try? c.decodeIfPresent(String.self, forKey: .label)
        risk = try? c.decodeIfPresent(String.self, forKey: .risk)
        confirm = try? c.decodeIfPresent(String.self, forKey: .confirm)
        auto = try? c.decodeIfPresent(Bool.self, forKey: .auto)
    }
    init(id: String, label: String?, risk: String? = "safe", confirm: String? = nil) {
        self.id = id; self.label = label; self.risk = risk; self.confirm = confirm
    }
}

struct PipelineTitle: Decodable, Hashable, Identifiable {
    var key: String
    var name: String
    var kind: String?
    var year: Int?
    var poster: String?
    var step: String?
    var status: String?
    var note: String?
    var since: Double?
    var progress: Double?
    var etaS: Double?
    var sizeBytes: Double?
    var detail: String?
    var requestedBy: String?
    var issue: String?
    var id: String { key }

    enum CodingKeys: String, CodingKey {
        case key, name, kind, year, poster, step, status, note, since, progress, etaS, sizeBytes, detail, requestedBy, issue
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? "Untitled"
        kind = try? c.decodeIfPresent(String.self, forKey: .kind)
        year = Loose.number(c, .year).map { Int($0) }   // text or number, as tvnames.polish sends it
        poster = try? c.decodeIfPresent(String.self, forKey: .poster)
        step = try? c.decodeIfPresent(String.self, forKey: .step)
        status = try? c.decodeIfPresent(String.self, forKey: .status)
        note = try? c.decodeIfPresent(String.self, forKey: .note)
        since = Loose.number(c, .since)
        progress = Loose.number(c, .progress).map { $0 > 1 ? $0 / 100 : $0 }
        etaS = Loose.number(c, .etaS)
        sizeBytes = Loose.number(c, .sizeBytes)
        detail = try? c.decodeIfPresent(String.self, forKey: .detail)
        requestedBy = try? c.decodeIfPresent(String.self, forKey: .requestedBy)
        issue = try? c.decodeIfPresent(String.self, forKey: .issue)
    }
}

/// One moment of the last day: each step's status word then.
struct PipelineHistoryPoint: Decodable, Hashable {
    var at: Double
    var steps: [String: String]
    enum CodingKeys: String, CodingKey { case at, steps }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = Loose.number(c, .at) ?? 0
        // The map sends {"fetch": "stuck"}; /history sends {"fetch": {"status": "stuck", ...}}. Keep the word.
        let raw = (try? c.decodeIfPresent([String: JSONValue].self, forKey: .steps)) ?? [:]
        steps = raw.compactMapValues { v in
            switch v {
            case .string(let s): s
            case .object(let o): if case .string(let s)? = o["status"] { s } else { nil }
            default: nil
            }
        }
    }
}

/// One title's road so far (GET /v1/admin/pipeline/title/{key}).
struct PipelineJourney: Decodable, Hashable {
    var key: String?
    var name: String?
    var kind: String?
    var year: Int?
    var poster: String?
    var step: String?
    var status: String?
    var note: String?
    var journey: [Leg]
    var fixes: [PipelineFix]

    struct Leg: Decodable, Hashable {
        var step: String
        var status: String?
        var at: Double?
        var note: String?
        enum CodingKeys: String, CodingKey { case step, status, at, note }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            step = try c.decode(String.self, forKey: .step)
            status = try? c.decodeIfPresent(String.self, forKey: .status)
            at = Loose.number(c, .at)
            note = try? c.decodeIfPresent(String.self, forKey: .note)
        }
    }

    enum CodingKeys: String, CodingKey { case key, name, kind, year, poster, step, status, note, journey, fixes }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try? c.decodeIfPresent(String.self, forKey: .key)
        name = try? c.decodeIfPresent(String.self, forKey: .name)
        kind = try? c.decodeIfPresent(String.self, forKey: .kind)
        year = Loose.number(c, .year).map { Int($0) }
        poster = try? c.decodeIfPresent(String.self, forKey: .poster)
        step = try? c.decodeIfPresent(String.self, forKey: .step)
        status = try? c.decodeIfPresent(String.self, forKey: .status)
        note = try? c.decodeIfPresent(String.self, forKey: .note)
        journey = Loose.rows(c, .journey)
        fixes = Loose.rows(c, .fixes)
    }
}

/// What a fix did, or with `dry_run` what it would do (POST /v1/admin/pipeline/fix, GET .../fix/runs/{run}).
/// `state`: preview, needs_confirm (send the same body again with `confirm` = `token`), running (poll the run),
/// done or failed. A danger fix's token is tied to the exact list in `preview` for 10 minutes.
struct PipelineFixReply: Decodable, Hashable {
    var ok: Bool?
    var state: String?
    var message: String?
    var run: String?
    var token: String?
    var confirm: String?
    var verified: Bool?
    var preview: Preview?
    var steps: [Step]

    struct Preview: Decodable, Hashable {
        var summary: String?
        var items: [Item]
        var count: Int?
        var bytes: Double?
        var nothing: Bool?
        struct Item: Decodable, Hashable {
            var name: String?; var detail: String?
        }
        enum CodingKeys: String, CodingKey { case summary, items, count, bytes, nothing }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            summary = try? c.decodeIfPresent(String.self, forKey: .summary)
            items = Loose.rows(c, .items)
            count = Loose.number(c, .count).map { Int($0) }
            bytes = Loose.number(c, .bytes)
            nothing = try? c.decodeIfPresent(Bool.self, forKey: .nothing)
        }
    }
    struct Step: Decodable, Hashable {
        var text: String?; var state: String?; var at: Double?
        enum CodingKeys: String, CodingKey { case text, state, at }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            text = try? c.decodeIfPresent(String.self, forKey: .text)
            state = try? c.decodeIfPresent(String.self, forKey: .state)
            at = Loose.number(c, .at)
        }
    }

    var finished: Bool { state == "done" || state == "failed" || (state == nil && ok != nil) }

    enum CodingKeys: String, CodingKey { case ok, state, message, run, token, confirm, verified, preview, steps, job }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        state = try? c.decodeIfPresent(String.self, forKey: .state)
        message = try? c.decodeIfPresent(String.self, forKey: .message)
        run = (try? c.decodeIfPresent(String.self, forKey: .run)) ?? Loose.number(c, .run).map { String(Int($0)) }
            ?? (try? c.decodeIfPresent(String.self, forKey: .job)) ?? Loose.number(c, .job).map { String(Int($0)) }
        token = try? c.decodeIfPresent(String.self, forKey: .token)
        confirm = try? c.decodeIfPresent(String.self, forKey: .confirm)
        verified = try? c.decodeIfPresent(Bool.self, forKey: .verified)
        preview = try? c.decodeIfPresent(Preview.self, forKey: .preview)
        steps = Loose.rows(c, .steps)
    }
}

/// Forgiving reads for pipeline bodies: numbers that may come as text, lists whose bad rows are skipped.
enum Loose {
    static func number<K: CodingKey>(_ c: KeyedDecodingContainer<K>, _ k: K) -> Double? {
        if let d = try? c.decodeIfPresent(Double.self, forKey: k) { return d }
        // "2024" or "2024-05-01" for a year, "12" for a count
        if let s = try? c.decodeIfPresent(String.self, forKey: k) {
            let t = s.trimmingCharacters(in: .whitespaces)
            return Double(t) ?? (k.stringValue == "year" ? Double(t.prefix(4)) : nil)
        }
        return nil
    }

    static func rows<K: CodingKey, T: Decodable>(_ c: KeyedDecodingContainer<K>, _ k: K) -> [T] {
        guard var list = try? c.nestedUnkeyedContainer(forKey: k) else { return [] }
        var out: [T] = []
        while !list.isAtEnd {
            if let row = try? list.decode(T.self) { out.append(row) }
            else { _ = try? list.decode(Skip.self) }
        }
        return out
    }

    private struct Skip: Decodable {}
}
