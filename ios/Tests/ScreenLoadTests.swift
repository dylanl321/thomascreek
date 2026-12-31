import Foundation

// From ios/: swiftc -parse-as-library App/Core/ScreenLoad.swift Tests/ScreenLoadTests.swift -o /tmp/screen-tests && /tmp/screen-tests
@main
struct ScreenLoadTests {
    static func main() {
        var screen = ScreenLoad<[String]>()
        let initial = screen.begin("doors")
        precondition(screen.loading && !screen.confirmed)
        screen.finish(initial, nil, failure: "Unavailable")
        precondition(!screen.loading && !screen.confirmed && screen.failure == "Unavailable")

        let retry = screen.begin("doors")
        screen.finish(retry, ([], nil), failure: nil)
        precondition(screen.confirmed && screen.value == [] && screen.failure == nil)
        let cached = screen.begin("doors")
        screen.finish(cached, ([], Date()), failure: nil)
        precondition(!screen.confirmed && screen.failure != nil)

        let first = screen.begin("comedy")
        let next = screen.begin("drama")
        screen.finish(next, (["Example"], nil), failure: nil)
        screen.finish(first, ([], nil), failure: nil)
        precondition(screen.confirmed && screen.value == ["Example"])
        let refresh = screen.begin("drama")
        screen.finish(refresh, nil, failure: "Offline")
        precondition(!screen.confirmed && screen.value == ["Example"] && screen.failure == "Offline")
        let denied = screen.begin("drama")
        screen.finish(denied, nil, failure: "Not allowed", keepPrevious: false)
        precondition(screen.value == nil && !screen.confirmed)
        let changed = screen.begin("movies")
        precondition(screen.value == nil && screen.failure == nil)
        screen.finish(changed, nil, failure: nil)
        precondition(!screen.loading && screen.failure != nil)

        var camera = PictureState.connecting
        camera.timeout()
        precondition(camera == .failed)
        camera = .playing
        camera.timeout()
        precondition(camera == .playing)
        print("Screen state checks passed")
    }
}
