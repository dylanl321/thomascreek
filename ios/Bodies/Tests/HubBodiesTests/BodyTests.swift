import Foundation
import XCTest
@testable import HubBodies

/// Each body the hub sends the phone, decoded with the app's model. A failure names the field that broke.
final class BodyTests: XCTestCase {
    /// The same decoder as HubClient.decoder: the hub sends snake_case.
    private let decoder: JSONDecoder = { let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase; return d }()

    func testTVStatusOnlyBelongsToItsInstallation() throws {
        let json = """
        {"devices":[{"id":"one","name":"Screen"},{"id":"two","name":"Screen",
          "playback_command":{"id":"second","version":1,"action":"play","phase":"received",
            "message":"Player received the request","superseded":"first"}}]}
        """
        let rows = try decoder.decode(TVDeviceList.self, from: Data(json.utf8)).devices
        XCTAssertNil(rows[0].playbackCommand)
        XCTAssertEqual(rows[1].playbackCommand?.id, "second")
        XCTAssertEqual(rows[1].playbackCommand?.phase, "received")
        XCTAssertEqual(rows[1].playbackCommand?.superseded, "first")
    }

    /// Fixture name -> decode with the model the app uses for that route.
    private lazy var decoders: [String: (Data) throws -> Any] = [
        "home": { try self.decoder.decode(HomeSnapshot.self, from: $0) },
        "me": { try self.decoder.decode(Me.self, from: $0) },
        "upkeep": { try self.decoder.decode(UpkeepBody.self, from: $0) },
        "web_signin": { try self.decoder.decode(WebSignIn.self, from: $0) },
        "house_guide": { try self.decoder.decode(HouseGuideList.self, from: $0) },
        "house_rooms": { try self.decoder.decode(HouseRoomList.self, from: $0) },
        "places": { try self.decoder.decode(PlacesBody.self, from: $0) },
        "apps": { try self.decoder.decode(AppsDirectory.self, from: $0) },
        "smart": { try self.decoder.decode(SmartList.self, from: $0) },
        "inbox": { try self.decoder.decode(InboxList.self, from: $0) },
        "activity": { try self.decoder.decode(ActivityList.self, from: $0) },
        "search": { try self.decoder.decode(SearchResults.self, from: $0) },
        "assistant_suggest": { try self.decoder.decode(AskSuggestions.self, from: $0) },
        "tv_explore": { try self.decoder.decode(TVFeed.self, from: $0) },
        "tv_rows": { try self.decoder.decode(TVFeed.self, from: $0) },
        "tv_upnext": { try (self.decoder.decode(TVFeed.self, from: $0), self.decoder.decode(UpNextPage.self, from: $0)) },
        "tv_guide": { try self.decoder.decode(TVGuidePage.self, from: $0) },
        "tv_choices": { try self.decoder.decode(TVPlaceChoices.self, from: $0) },
        "tv_players": { try self.decoder.decode(TVPlayerList.self, from: $0) },
        "tv_series": { try self.decoder.decode(TVSeriesPage.self, from: $0) },
        "tv_movies": { try self.decoder.decode(TVMoviePage.self, from: $0) },
        "devices_join": { try self.decoder.decode(JoinCode.self, from: $0) },
        "kids_ratings": { try self.decoder.decode(KidRatings.self, from: $0) },
        "tv_phone_next": { try self.decoder.decode(PlayNextReply.self, from: $0) },
        "tv_phone_queue": { try self.decoder.decode(PlayQueue.self, from: $0) },
        "tv_phone_segments": { try self.decoder.decode(PlaySegments.self, from: $0) },
        "tree": { try self.decoder.decode(TreeLights.self, from: $0) },
        "dinner": { try self.decoder.decode(DinnerCall.self, from: $0) },
        "sport_teams": { try self.decoder.decode(SportLeagues.self, from: $0) },
        "sport_teams_league": { try self.decoder.decode(SportTeamList.self, from: $0) },
        "sport_mine": { try self.decoder.decode(MySport.self, from: $0) },
        "taste": { try self.decoder.decode(TasteProfile.self, from: $0) },
        "use": { try self.decoder.decode(UseProfile.self, from: $0) },
        "cameras_search": { try self.decoder.decode(CameraSearch.self, from: $0) },
        "cameras_overnight": { try self.decoder.decode(CameraOvernight.self, from: $0) },
        "cameras_events": { try self.decoder.decode(CameraEvents.self, from: $0) },
        "cameras_days": { try self.decoder.decode(CameraDays.self, from: $0) },
        "cameras_recordings": { try self.decoder.decode(CameraRecordings.self, from: $0) },
        "routines": { try self.decoder.decode(RoutinesPage.self, from: $0) },
        "digest": { try self.decoder.decode(DigestPage.self, from: $0) },
        "ai": { try self.decoder.decode(AISummary.self, from: $0) },
        "network_activity": { try self.decoder.decode(NetworkActivity.self, from: $0) },
        "pipeline_map": { try self.decoder.decode(PipelineMap.self, from: $0) },
        "pipeline_title": { try self.decoder.decode(PipelineTitle.self, from: $0) },
        "devices_tidy": { try self.decoder.decode(DeviceTidyPage.self, from: $0) },
    ]

    private func fixtures() throws -> [URL] {
        let dir = try XCTUnwrap(Bundle.module.url(forResource: "Fixtures", withExtension: nil))
        return try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "json" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
    }

    func testEveryFixtureDecodesWithTheAppsModel() throws {
        let files = try fixtures()
        XCTAssertFalse(files.isEmpty, "no fixtures: run IOS_FIXTURES=update on the hub's test_ios_bodies.py")
        for file in files {
            let name = file.deletingPathExtension().lastPathComponent
            guard let decode = decoders[name] else {
                XCTFail("\(name).json has no decode test: add it to BodyTests.decoders")
                continue
            }
            do {
                _ = try decode(try Data(contentsOf: file))
            } catch {
                XCTFail("\(name).json doesn't decode: \(Self.explain(error))")
            }
        }
    }

    func testEvenAnAdminLosesChristmasOutOfSeason() throws {
        func admin(_ caps: String) throws -> Me {
            let json = #"{"person":{"id":"a","name":"A"},"role":"admin","capabilities":[\#(caps)]}"#
            return try decoder.decode(Me.self, from: Data(json.utf8))
        }
        let january = try admin(""), december = try admin(#""holiday.full","holiday.looks","holiday.pick""#)
        XCTAssertTrue(january.can(.doors))
        for c in [Capability.holidayFull, .holidayLooks, .holidayPick] {
            XCTAssertFalse(january.can(c))
            XCTAssertTrue(december.can(c))
        }
    }

    func testEveryDecodeHasItsFixture() throws {
        let names = Set(try fixtures().map { $0.deletingPathExtension().lastPathComponent })
        for name in decoders.keys where !names.contains(name) {
            XCTFail("\(name) has a decode test but no fixture")
        }
    }

    func testThePlayerBodiesKeepWhatTheScreenNeeds() throws {
        func data(_ name: String) throws -> Data {
            try Data(contentsOf: try XCTUnwrap(try fixtures().first { $0.lastPathComponent == name + ".json" }))
        }
        let next = try XCTUnwrap(try decoder.decode(PlayNextReply.self, from: data("tv_phone_next")).next)
        XCTAssertTrue(next.episodeId.hasPrefix("ep:"))
        XCTAssertEqual(next.line, "S1 E2 · Next")
        let items = try XCTUnwrap(try decoder.decode(PlayQueue.self, from: data("tv_phone_queue")).items)
        XCTAssertEqual(items.count, 2)
        XCTAssertFalse(items[0].isEpisode)
        XCTAssertEqual(items[1].line, "Cartoon Show · S1 E2")
        // The last episode of a series, and a hub that knows no sections
        XCTAssertNil(try decoder.decode(PlayNextReply.self, from: Data("{}".utf8)).next)
        let parts = try decoder.decode(PlaySegments.self, from: Data(#"{"segments":[{"kind":"intro","start_s":12.5,"end_s":70}]}"#.utf8))
        XCTAssertEqual(parts.segments?.first?.label, "Skip intro")
    }

    /// `year` comes as text from the provider and as a number when the hub read it out of the name; a page mixing
    /// both (the live Movies tab) must decode, and a row without it too.
    func testAFilmPageTakesTheYearAsTextOrNumber() throws {
        let body = #"{"movies": [{"id": "a", "name": "Dune (2021)", "year": 2021}, {"id": "b", "name": "Heat", "year": "1995"},"#
            + #" {"id": "c", "name": "Up", "year": null}, {"id": "d", "name": "Cars"}]}"#
        let page = try decoder.decode(TVMoviePage.self, from: Data(body.utf8))
        XCTAssertEqual(page.movies.map(\.year), ["2021", "1995", nil, nil])
    }

    func testAKidsTVOnlyOffersChildren() throws {
        let body = #"{"rooms": [{"id": "den", "name": "Den"}], "people": [{"id": "a", "name": "Parent", "child": false},"#
            + #" {"id": "b", "name": "Child", "child": true}], "screens": [{"entity_id": "media_player.lg", "name": "LG","#
            + #" "inputs": ["HDMI 1"]}]}"#
        let choices = try decoder.decode(TVPlaceChoices.self, from: Data(body.utf8))
        XCTAssertEqual(choices.canOpen(kids: true).map(\.id), ["b"])
        XCTAssertEqual(choices.canOpen(kids: false).map(\.id), ["a", "b"])
        XCTAssertEqual(choices.screens.first?.inputs, ["HDMI 1"])
        let typed = try decoder.decode(TVPlaceScreen.self, from: Data(#"{"entity_id": null, "name": "The LG", "input": null}"#.utf8))
        XCTAssertNil(typed.entityId)
    }

    func testTheCameraWordsKeepWhatTheScreenNeeds() throws {
        func data(_ name: String) throws -> Data {
            try Data(contentsOf: try XCTUnwrap(try fixtures().first { $0.lastPathComponent == name + ".json" }))
        }
        let found = try decoder.decode(CameraSearch.self, from: data("cameras_search"))
        XCTAssertTrue(found.answer.hasPrefix("A package was left at the front door"))
        XCTAssertEqual(found.items.first?.label, "package")
        XCTAssertNotNil(found.items.first?.line)
        let night = try decoder.decode(CameraOvernight.self, from: data("cameras_overnight"))
        XCTAssertNotNil(night.summary)
        XCTAssertFalse(night.visits?.isEmpty ?? true)
        let days = try decoder.decode(CameraDays.self, from: data("cameras_days")).days
        XCTAssertEqual(days.first?.day, "2026-11-17")
        XCTAssertNotNil(days.first?.date)
        let rec = try decoder.decode(CameraRecordings.self, from: data("cameras_recordings"))
        XCTAssertEqual(rec.days.first?.hours.first?.minutes, 60)
        XCTAssertEqual(CameraEvent.kind(of: "Truck"), "car")
        // A person with no cameras gets no summary
        XCTAssertNil(try decoder.decode(CameraOvernight.self, from: Data(#"{"day":"2026-11-17","summary":null,"visits":[]}"#.utf8)).summary)
    }

    /// The basement's rooms are one tile on House, once, and its 3D rooms belong to it.
    func testAGroupOfRoomsIsOneTile() throws {
        let data = try Data(contentsOf: try XCTUnwrap(try fixtures().first { $0.lastPathComponent == "home.json" }))
        let home = try decoder.decode(HomeSnapshot.self, from: data)
        let group = try XCTUnwrap(home.group("basement"))
        XCTAssertEqual(Set(group.roomIds), ["living_room", "theo_room"])
        XCTAssertEqual(home.rooms(in: group).count, 2)
        let tiles = home.roomSections.flatMap(\.tiles)
        XCTAssertEqual(tiles.filter { $0 == .group(group) }.count, 1)
        XCTAssertFalse(tiles.contains { t in group.roomIds.contains { t.id == "room:" + $0 } })
        XCTAssertTrue(tiles.contains { $0.id == "room:kitchen" })
        XCTAssertFalse(home.roomSections.contains { $0.tiles.isEmpty })     // the floor whose only room is in the group
        XCTAssertEqual(home.group(ofModel: "any", room: "living_room")?.id, "basement")
        XCTAssertNil(home.group(ofModel: "any", room: "kitchen"))
        // An older hub knows no groups: every room keeps its tile.
        var old = home
        old.groups = nil
        XCTAssertEqual(old.roomSections.flatMap(\.tiles).count, home.rooms?.count)
        // On no floor at all, the group still shows.
        old.groups = [group]; old.floors = [Floor(id: "main", name: "Main Floor", roomIds: ["kitchen"])]
        XCTAssertEqual(old.roomSections.last?.tiles, [.group(group)])
        XCTAssertEqual(old.roomSections.map(\.needsTitle), [true, false])
    }

    /// Something playing without a title once cost the phone the whole house: every room showed as offline.
    func testAPlayerWithoutATitleKeepsTheHouse() throws {
        let data = try Data(contentsOf: try XCTUnwrap(try fixtures().first { $0.lastPathComponent == "home.json" }))
        var body = try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        body["now_playing"] = [["device_id": "media_player.tv", "room_id": NSNull(), "title": NSNull(), "state": "playing"]]
        let home = try decoder.decode(HomeSnapshot.self, from: JSONSerialization.data(withJSONObject: body))
        XCTAssertFalse(home.rooms?.isEmpty ?? true)
        XCTAssertEqual(home.nowPlaying?.first?.title, "Playing")
    }

    func testTheFeedKeepsWhatAScreenNeeds() throws {
        let data = try Data(contentsOf: try XCTUnwrap(try fixtures().first { $0.lastPathComponent == "tv_upnext.json" }))
        let page = try decoder.decode(UpNextPage.self, from: data)
        let item = try XCTUnwrap(page.rows.flatMap(\.items).first)
        XCTAssertFalse(item.title.isEmpty)
        XCTAssertNotNil(item.episodeId ?? item.movieId ?? item.channelKey)
    }

    private static func explain(_ error: Error) -> String {
        guard let e = error as? DecodingError else { return "\(error)" }
        func path(_ c: DecodingError.Context) -> String { c.codingPath.map(\.stringValue).joined(separator: ".") }
        switch e {
        case .keyNotFound(let key, let c): return "missing \(path(c)).\(key.stringValue)"
        case .typeMismatch(let type, let c): return "\(path(c)) is not \(type): \(c.debugDescription)"
        case .valueNotFound(let type, let c): return "\(path(c)) is null, expected \(type)"
        case .dataCorrupted(let c): return "\(path(c)): \(c.debugDescription)"
        @unknown default: return "\(e)"
        }
    }
}
