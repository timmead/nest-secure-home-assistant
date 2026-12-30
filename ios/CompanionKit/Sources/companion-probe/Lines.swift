import Foundation

func say(_ what: String, _ values: [String: String] = [:]) {
    let line = try! JSONEncoder().encode(values.merging(["what": what]) { $1 })
    FileHandle.standardOutput.write(line + Data("\n".utf8))
}

func bytes(_ hex: String) -> Data {
    let digits = hex.compactMap(\.hexDigitValue)
    return Data(stride(from: 0, to: digits.count - 1, by: 2).map { UInt8(digits[$0] * 16 + digits[$0 + 1]) })
}
