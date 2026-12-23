// HTML file -> PNG of the whole page through WebKit, at twice its CSS size,
// then the page title, if it has one, as " fit: <title>".
//   snap <in.html> <out.png> <css width>        (build.sh compiles it)
import Cocoa
import WebKit

let args = CommandLine.arguments
let width = args.count == 4 ? Double(args[3]) ?? 0 : 0
guard width > 0 else {
    print("usage: snap <in.html> <out.png> <css width>")
    exit(2)
}
let input = URL(fileURLWithPath: args[1]), output = URL(fileURLWithPath: args[2])

final class Snapper: NSObject, WKNavigationDelegate {
    let web = WKWebView(frame: NSRect(x: 0, y: 0, width: width, height: 1000))
    let window: NSWindow
    var status: Int32?

    override init() {
        window = NSWindow(contentRect: web.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        super.init()
        window.contentView = web
        web.navigationDelegate = self
        web.loadFileURL(input, allowingReadAccessTo: input.deletingLastPathComponent())
    }

    func fail(_ what: Any) { print("failed: \(what)"); status = 1 }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { fail(error) }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        // The body's own height: the document's is never less than the window's.
        web.evaluateJavaScript("Math.ceil(document.body.getBoundingClientRect().height)") { height, _ in
            let size = NSSize(width: width, height: (height as? NSNumber)?.doubleValue ?? 1000)
            self.window.setContentSize(size)
            self.web.frame = NSRect(origin: .zero, size: size)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.capture(size) }
        }
    }

    func capture(_ size: NSSize) {
        let config = WKSnapshotConfiguration()
        config.rect = NSRect(origin: .zero, size: size)
        config.snapshotWidth = NSNumber(value: Double(size.width))
        web.takeSnapshot(with: config) { image, error in
            guard let tiff = image?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
                  let png = rep.representation(using: .png, properties: [:]) else { return self.fail(error as Any) }
            do { try png.write(to: output) } catch { return self.fail(error) }
            // The page may say whether it fit in its title (cards.py's fit check).
            let title = self.web.title.map { $0.isEmpty ? "" : " fit: \($0)" } ?? ""
            print("\(output.lastPathComponent): \(rep.pixelsWide)x\(rep.pixelsHigh)\(title)")
            self.status = 0
        }
    }
}

_ = NSApplication.shared
let snapper = Snapper()
let deadline = Date(timeIntervalSinceNow: 30)
while snapper.status == nil && Date() < deadline { RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02)) }
exit(snapper.status ?? 1)
