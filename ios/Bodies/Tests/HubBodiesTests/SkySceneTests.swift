import Foundation
import XCTest
@testable import HubBodies

final class SkySceneTests: XCTestCase {
    private func scene(_ hour: Double, _ w: SkyWeather = .init()) -> SkyScene {
        SkyScene(minute: hour * 60, sunrise: "2026-12-24T07:22", sunset: "2026-12-24T16:52", weather: w)
    }

    func testTheHubsSkyIsRead() throws {
        let json = #"{"temp": 40, "sunrise": "2026-12-24T07:22", "sky": {"clouds": 0.96, "rain": 0.6, "snow": 0, "fog": 0, "wind": -12, "thunder": true, "moon": 182, "zone": -300}}"#
        let w = try JSONDecoder().decode(HomeSnapshot.Weather.self, from: Data(json.utf8))
        XCTAssertEqual(w.sky, SkyWeather(clouds: 0.96, rain: 0.6, wind: -12, thunder: true, moon: 182, zone: -300))
        let old = try JSONDecoder().decode(HomeSnapshot.Weather.self, from: Data(#"{"temp": 40}"#.utf8))
        XCTAssertNil(old.sky)   // an older hub: Home keeps its picture as it was
    }

    func testAPhoneFarAwayShowsTheHousesHour() {
        // 1:30 am UTC is 8:30 pm at the house.
        let at = Date(timeIntervalSince1970: 1_798_076_200 - 1_798_076_200.truncatingRemainder(dividingBy: 86400) + 5400)
        XCTAssertEqual(SkyWeather(zone: -300).minute(at: at), 20.5 * 60, accuracy: 0.01)
    }

    func testTheSunIsUpByDayAndTheFullMoonAtNight() {
        let noon = scene(12), night = scene(23.5)
        XCTAssertEqual(noon.dark, 0); XCTAssertEqual(noon.sun, 1); XCTAssertEqual(noon.moon, 0); XCTAssertEqual(noon.stars, 0)
        XCTAssertLessThan(noon.sunY, 0.2)
        XCTAssertEqual(night.dark, 1); XCTAssertEqual(night.sun, 0); XCTAssertEqual(night.moon, 1); XCTAssertEqual(night.stars, 1)
        XCTAssertEqual(night.top, SkyColor(0x0A0F24))
        XCTAssertEqual(scene(0.2).top, SkyColor(0x0A0F24))
    }

    func testRainTurnsTheSkyGreyAndTheCloudsDark() {
        let clear = scene(12), rain = scene(12, .init(clouds: 1, rain: 0.8))
        XCTAssertGreaterThan(clear.top.b - clear.top.r, rain.top.b - rain.top.r)
        XCTAssertLessThan(rain.cloudLit.r, clear.cloudLit.r)
        XCTAssertEqual(scene(12, .init(fog: 1)).sun, 0)
    }
}
