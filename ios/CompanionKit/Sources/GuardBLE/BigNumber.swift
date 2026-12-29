// Derived from Nest Secure Resurrection (ios/Packages/NestGuardCore), Apache License 2.0. See NOTICE.
// Changed for this app.
import Foundation

/// An unsigned integer of any size, for the key agreement. Not constant in time.
struct BigNumber: Equatable, Comparable, Sendable {
    /// Base 2^32, lowest first, without zeros at the end.
    private(set) var limbs: [UInt32]

    static let zero = BigNumber(limbs: [])
    static let one = BigNumber(limbs: [1])

    init(limbs: [UInt32]) {
        self.limbs = limbs
        while self.limbs.last == 0 { self.limbs.removeLast() }
    }

    init(littleEndian bytes: some Collection<UInt8>) {
        var limbs = [UInt32](repeating: 0, count: (bytes.count + 3) / 4)
        for (i, byte) in bytes.enumerated() { limbs[i / 4] |= UInt32(byte) << (8 * (i % 4)) }
        self.init(limbs: limbs)
    }

    init(bigEndian bytes: some BidirectionalCollection<UInt8>) { self.init(littleEndian: Array(bytes.reversed())) }

    /// Only for constants.
    init(hex: String) {
        let digits = hex.compactMap(\.hexDigitValue)
        self.init(bigEndian: stride(from: 0, to: digits.count, by: 2).map { UInt8(digits[$0] * 16 + digits[$0 + 1]) })
    }

    var bitWidth: Int { limbs.last.map { limbs.count * 32 - $0.leadingZeroBitCount } ?? 0 }

    func bit(_ index: Int) -> Bool { index / 32 < limbs.count && limbs[index / 32] >> (index % 32) & 1 == 1 }

    /// Without zeros in front; nothing for zero.
    var bigEndian: Data {
        Data((0..<(bitWidth + 7) / 8).reversed().map { UInt8(truncatingIfNeeded: limbs[$0 / 4] >> (8 * ($0 % 4))) })
    }

    /// The number must fit.
    func littleEndian(count: Int) -> Data {
        let bytes = Data(bigEndian.reversed())
        precondition(bytes.count <= count)
        return bytes + Data(repeating: 0, count: count - bytes.count)
    }

    static func < (a: BigNumber, b: BigNumber) -> Bool {
        if a.limbs.count != b.limbs.count { return a.limbs.count < b.limbs.count }
        for i in a.limbs.indices.reversed() where a.limbs[i] != b.limbs[i] { return a.limbs[i] < b.limbs[i] }
        return false
    }

    static func + (a: BigNumber, b: BigNumber) -> BigNumber {
        var sum: [UInt32] = [], carry: UInt64 = 0
        for i in 0...max(a.limbs.count, b.limbs.count) {
            carry += UInt64(i < a.limbs.count ? a.limbs[i] : 0) + UInt64(i < b.limbs.count ? b.limbs[i] : 0)
            sum.append(UInt32(truncatingIfNeeded: carry))
            carry >>= 32
        }
        return BigNumber(limbs: sum)
    }

    /// `a` must not be smaller than `b`.
    static func - (a: BigNumber, b: BigNumber) -> BigNumber {
        precondition(a >= b)
        var rest = a.limbs, borrow: Int64 = 0
        for i in rest.indices {
            let difference = Int64(rest[i]) - Int64(i < b.limbs.count ? b.limbs[i] : 0) - borrow
            borrow = difference < 0 ? 1 : 0
            rest[i] = UInt32(truncatingIfNeeded: difference)
        }
        return BigNumber(limbs: rest)
    }

    static func * (a: BigNumber, b: BigNumber) -> BigNumber {
        var product = [UInt32](repeating: 0, count: a.limbs.count + b.limbs.count)
        for i in a.limbs.indices {
            var carry: UInt64 = 0
            for j in b.limbs.indices {
                carry += UInt64(a.limbs[i]) * UInt64(b.limbs[j]) + UInt64(product[i + j])
                product[i + j] = UInt32(truncatingIfNeeded: carry)
                carry >>= 32
            }
            product[i + b.limbs.count] = UInt32(carry)
        }
        return BigNumber(limbs: product)
    }

    static func % (a: BigNumber, modulus: BigNumber) -> BigNumber {
        precondition(modulus != .zero)
        var rest = BigNumber.zero
        for index in (0..<a.bitWidth).reversed() {
            var carry: UInt32 = a.bit(index) ? 1 : 0
            for i in rest.limbs.indices { (rest.limbs[i], carry) = (rest.limbs[i] << 1 | carry, rest.limbs[i] >> 31) }
            if carry != 0 { rest.limbs.append(carry) }
            if rest >= modulus { rest = rest - modulus }
        }
        return rest
    }

    static func random(below bound: BigNumber) -> BigNumber {
        while true {
            var limbs = bound.limbs.map { _ in UInt32.random(in: .min ... .max) }
            limbs[limbs.count - 1] &= .max >> bound.limbs.last!.leadingZeroBitCount
            let number = BigNumber(limbs: limbs)
            if number < bound { return number }
        }
    }
}

/// Multiplies modulo an odd number by Montgomery's method. The upstream code divides bit by bit
/// instead, which takes a debug build too long while the Guard waits.
struct Field: Sendable {
    let modulus: BigNumber
    /// -1 / modulus, modulo 2^32.
    private let inverse: UInt32
    /// R² modulo the modulus, where R is 2^32 for each limb.
    private let squareOfR: BigNumber

    init(_ modulus: BigNumber) {
        precondition(modulus.bit(0))
        self.modulus = modulus
        var inverse: UInt32 = 1
        for _ in 0..<5 { inverse &*= 2 &- modulus.limbs[0] &* inverse }
        self.inverse = 0 &- inverse
        squareOfR = BigNumber(limbs: [UInt32](repeating: 0, count: 2 * modulus.limbs.count) + [1]) % modulus
    }

    /// a · b / R. Both must be below the modulus.
    private func reduced(_ a: BigNumber, _ b: BigNumber) -> BigNumber {
        let n = modulus.limbs.count, m = modulus.limbs
        let a = a.limbs + [UInt32](repeating: 0, count: n - a.limbs.count)
        var t = [UInt32](repeating: 0, count: n + 2)
        for digit in b.limbs + [UInt32](repeating: 0, count: n - b.limbs.count) {
            var carry: UInt64 = 0
            for j in 0..<n {
                carry += UInt64(a[j]) * UInt64(digit) + UInt64(t[j])
                t[j] = UInt32(truncatingIfNeeded: carry)
                carry >>= 32
            }
            carry += UInt64(t[n])
            t[n] = UInt32(truncatingIfNeeded: carry)
            t[n + 1] = UInt32(carry >> 32)
            let factor = UInt64(t[0] &* inverse)
            carry = (UInt64(t[0]) + factor * UInt64(m[0])) >> 32
            for j in 1..<n {
                carry += factor * UInt64(m[j]) + UInt64(t[j])
                t[j - 1] = UInt32(truncatingIfNeeded: carry)
                carry >>= 32
            }
            carry += UInt64(t[n])
            t[n - 1] = UInt32(truncatingIfNeeded: carry)
            t[n] = t[n + 1] + UInt32(carry >> 32)
        }
        let result = BigNumber(limbs: t)
        return result >= modulus ? result - modulus : result
    }

    func product(_ factors: BigNumber...) -> BigNumber {
        factors.dropFirst().reduce(factors[0]) { reduced(reduced($0, squareOfR), $1) }
    }

    /// `base` must be below the modulus.
    func power(_ base: BigNumber, _ exponent: BigNumber) -> BigNumber {
        let base = reduced(base, squareOfR)
        var result = reduced(.one, squareOfR)
        for index in (0..<exponent.bitWidth).reversed() {
            result = reduced(result, result)
            if exponent.bit(index) { result = reduced(result, base) }
        }
        return reduced(result, .one)
    }
}
