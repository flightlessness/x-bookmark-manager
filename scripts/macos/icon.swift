import AppKit
let directory = URL(fileURLWithPath: CommandLine.arguments[1])
for size in [16,32,128,256,512] {
    for scale in [1,2] {
        let px = size * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px,
          bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
          colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        let transform = NSAffineTransform()
        transform.scale(by: CGFloat(px) / 1024)
        transform.concat()
        let base = NSBezierPath(roundedRect: NSRect(x:76,y:76,width:872,height:872), xRadius:192,yRadius:192)
        NSGradient(starting:NSColor(srgbRed:0.12,green:0.29,blue:0.34,alpha:1),
                   ending:NSColor(srgbRed:0.055,green:0.12,blue:0.21,alpha:1))!.draw(in:base,angle:-60)
        let card = NSBezierPath(roundedRect: NSRect(x:233,y:241,width:558,height:542), xRadius:78,yRadius:78)
        NSColor(srgbRed:0.94,green:0.98,blue:1,alpha:1).setFill()
        card.fill()
        let ribbon = NSBezierPath()
        ribbon.move(to:NSPoint(x:546,y:783))
        for (x,y) in [(698,783),(698,481),(622,543),(546,481)] { ribbon.line(to:NSPoint(x:x,y:y)) }
        ribbon.close()
        NSColor(srgbRed:0.05,green:0.66,blue:0.55,alpha:1).setFill()
        ribbon.fill()
        NSColor(srgbRed:0.12,green:0.27,blue:0.32,alpha:1).setFill()
        for (y,w) in [(584,140),(465,140),(346,372)] {
            NSBezierPath(roundedRect:NSRect(x:322,y:y,width:w,height:49),xRadius:24,yRadius:24).fill()
        }
        NSGraphicsContext.restoreGraphicsState()
        let file = "icon_\(size)x\(size)" + (scale == 2 ? "@2x" : "") + ".png"
        try bitmap.representation(using:.png, properties:[:])!.write(to: directory.appendingPathComponent(file))
    }
}
