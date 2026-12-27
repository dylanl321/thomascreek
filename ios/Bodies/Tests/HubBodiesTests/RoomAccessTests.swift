import XCTest
@testable import HubBodies

final class RoomAccessTests: XCTestCase {
    func testDoorControlsDoNotImplyActivityAccess() {
        var me = Me(person: Person(id: "test", name: "Test profile"), role: .adult, capabilities: ["doors"])
        XCTAssertFalse(me.canReadDoorHistory)
        me.capabilities.append("activity")
        XCTAssertTrue(me.canReadDoorHistory)
        me.role = .admin
        me.capabilities = ["doors"]
        XCTAssertFalse(me.canReadDoorHistory)
    }

    func testOnlyAvailableLightsWithHubPermissionJoinTheRoomAction() throws {
        let data = Data("""
        [
          {"id":"a","name":"Lamp","kind":"light","state":{},"available":true,"actions":["light.set"]},
          {"id":"b","name":"Fan","kind":"fan","state":{},"actions":["fan.set"]},
          {"id":"c","name":"Plug","kind":"switch","state":{},"actions":["switch.set"]},
          {"id":"d","name":"Bulb","kind":"light","state":{},"actions":[]},
          {"id":"e","name":"Strip","kind":"light","state":{},"actions":["light.set"],"available":false},
          {"id":"f","name":"Spot","kind":"light","state":{"available":false},"actions":["light.set"]},
          {"id":"g","name":"Shade","kind":"light","state":{}}
        ]
        """.utf8)
        let devices = try JSONDecoder().decode([DeviceItem].self, from: data)
        XCTAssertEqual(devices.filter(\.canSetRoomLight).map(\.id), ["a"])
        XCTAssertFalse(devices.dropFirst().contains(where: \.canSetRoomLight))
    }
}
