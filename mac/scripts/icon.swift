// Draws the app icon: three clips stacked into one, on a dark tile. Usage: swift icon.swift OUT.iconset
import AppKit

let out = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)

func draw(_ pixels: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let scale = CGFloat(pixels) / 1024
    NSGraphicsContext.current!.cgContext.scaleBy(x: scale, y: scale)

    NSColor(red: 0.11, green: 0.13, blue: 0.17, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 186, yRadius: 186).fill()

    // Back to front, each a little larger and nearer.
    let frames: [(NSRect, NSColor)] = [
        (NSRect(x: 322, y: 590, width: 380, height: 150), NSColor(red: 0.27, green: 0.34, blue: 0.43, alpha: 1)),
        (NSRect(x: 278, y: 500, width: 468, height: 190), NSColor(red: 0.45, green: 0.56, blue: 0.68, alpha: 1)),
        (NSRect(x: 232, y: 282, width: 560, height: 350), NSColor(red: 0.96, green: 0.95, blue: 0.92, alpha: 1)),
    ]
    for (rect, color) in frames {
        color.setFill()
        NSBezierPath(roundedRect: rect, xRadius: 44, yRadius: 44).fill()
    }
    let play = NSBezierPath()
    play.move(to: NSPoint(x: 455, y: 367))
    play.line(to: NSPoint(x: 455, y: 547))
    play.line(to: NSPoint(x: 605, y: 457))
    play.close()
    play.lineJoinStyle = .round
    play.lineWidth = 28
    NSColor(red: 0.85, green: 0.33, blue: 0.20, alpha: 1).set()
    play.fill()
    play.stroke()
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

for size in [16, 32, 128, 256, 512] {
    try draw(size).write(to: out.appending(path: "icon_\(size)x\(size).png"))
    try draw(size * 2).write(to: out.appending(path: "icon_\(size)x\(size)@2x.png"))
}
