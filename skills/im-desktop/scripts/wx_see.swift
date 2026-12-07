// 微信辅助小工具，补 agent-desktop 看不到的两样东西。只读，不改界面。
//
//   wx_see search <微信pid>
//     读搜索浮层（agent-desktop 不暴露这个无标题弹窗），输出 [{id, text, x, y, w, h}]，坐标是屏幕点。
//
//   wx_see bubbles <png> <scale>   (stdin: [{"avatar_l":[x,y,w,h], "avatar_r":[...], "name":[...]}], 屏幕点)
//     在整屏截图上判断每条消息的头像在左还是右（左=对方，右=自己），并用系统 OCR 读群聊发言人名字。
//     输出 [{left, right, name}]，left/right 是头像区域里非背景像素的占比。
import ApplicationServices
import AppKit
import Foundation
import Vision

func emit(_ obj: Any) {
    let data = try! JSONSerialization.data(withJSONObject: obj, options: [])
    print(String(data: data, encoding: .utf8)!)
}

func attr(_ e: AXUIElement, _ n: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(e, n as CFString, &v) == .success ? v : nil
}

func frame(_ e: AXUIElement) -> (Double, Double, Double, Double) {
    var p = CGPoint.zero, s = CGSize.zero
    if let pv = attr(e, "AXPosition") { AXValueGetValue(pv as! AXValue, .cgPoint, &p) }
    if let sv = attr(e, "AXSize") { AXValueGetValue(sv as! AXValue, .cgSize, &s) }
    return (Double(p.x), Double(p.y), Double(s.width), Double(s.height))
}

func search(_ pid: pid_t) {
    let app = AXUIElementCreateApplication(pid)
    var out: [[String: Any]] = []
    for w in (attr(app, "AXWindows") as? [AXUIElement]) ?? [] {
        for c in (attr(w, "AXChildren") as? [AXUIElement]) ?? [] where (attr(c, "AXIdentifier") as? String) == "search_list" {
            for item in (attr(c, "AXChildren") as? [AXUIElement]) ?? [] {
                let (x, y, wd, h) = frame(item)
                out.append(["id": (attr(item, "AXIdentifier") as? String) ?? "",
                            "text": (attr(item, "AXTitle") as? String) ?? (attr(item, "AXValue") as? String) ?? "",
                            "x": x, "y": y, "w": wd, "h": h])
            }
        }
    }
    emit(out)
}

func bubbles(_ path: String, _ scale: Double) {
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        FileHandle.standardError.write("读不了截图 \(path)\n".data(using: .utf8)!); exit(2)
    }
    let W = cg.width, H = cg.height
    let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4,
                        space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    ctx.draw(cg, in: CGRect(x: 0, y: 0, width: W, height: H))
    let px = ctx.data!.bindMemory(to: UInt8.self, capacity: W * H * 4)

    func ink(_ r: [Double]) -> Double {  // 区域内和聊天背景（约 #FAFAFA）差别明显的像素占比
        let x0 = Int(r[0] * scale), y0 = Int(r[1] * scale), x1 = Int((r[0] + r[2]) * scale), y1 = Int((r[1] + r[3]) * scale)
        var n = 0, hit = 0
        for y in stride(from: max(0, y0), to: min(H, y1), by: 2) {
            for x in stride(from: max(0, x0), to: min(W, x1), by: 2) {
                let i = (y * W + x) * 4
                let d = abs(Int(px[i]) - 250) + abs(Int(px[i + 1]) - 250) + abs(Int(px[i + 2]) - 250)
                n += 1; if d > 30 { hit += 1 }
            }
        }
        return n == 0 ? 0 : Double(hit) / Double(n)
    }

    func ocr(_ r: [Double]) -> String {
        let rect = CGRect(x: r[0] * scale, y: r[1] * scale, width: r[2] * scale, height: r[3] * scale)
            .intersection(CGRect(x: 0, y: 0, width: W, height: H))
        guard !rect.isEmpty, let crop = cg.cropping(to: rect) else { return "" }
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = ["zh-Hans", "en-US"]
        req.usesLanguageCorrection = false
        try? VNImageRequestHandler(cgImage: crop, options: [:]).perform([req])
        return (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: " ")
    }

    let input = FileHandle.standardInput.readDataToEndOfFile()
    let items = (try? JSONSerialization.jsonObject(with: input)) as? [[String: [Double]]] ?? []
    emit(items.map { it -> [String: Any] in
        var o: [String: Any] = ["left": ink(it["avatar_l"] ?? []), "right": ink(it["avatar_r"] ?? [])]
        if let n = it["name"] { o["name"] = ocr(n) }
        return o
    })
}

let args = CommandLine.arguments
if args.count >= 3 && args[1] == "search", let pid = pid_t(args[2]) {
    search(pid)
} else if args.count >= 4 && args[1] == "bubbles", let s = Double(args[3]) {
    bubbles(args[2], s)
} else {
    FileHandle.standardError.write("用法: wx_see search <pid> | wx_see bubbles <png> <scale>\n".data(using: .utf8)!)
    exit(2)
}
