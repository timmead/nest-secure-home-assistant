import SwiftUI

/// The look of the Guard: a pale disc with a rim of light, round keys, and digits lit in warm white.
enum Theme {
    /// The colours of the light ring. The Guard uses the same ones for the same things.
    static let armed = Color(red: 0.09, green: 0.66, blue: 0.80)
    static let arming = adaptive(light: (0.25, 0.77, 0.54), dark: (0.50, 0.89, 0.70))
    static let entry = Color(red: 0.97, green: 0.71, blue: 0)
    static let alarm = Color(red: 0.94, green: 0.25, blue: 0.31)
    static let unlit = adaptive(light: (0.82, 0.84, 0.85), dark: (0.26, 0.30, 0.33))

    /// Behind white text.
    static let urgent = Color(red: 0.81, green: 0.12, blue: 0.18)
    static let key = Color(red: 0.28, green: 0.33, blue: 0.35)
    static let digit = Color(red: 1, green: 0.93, blue: 0.84)
    static let mark = Color(red: 0.37, green: 0.83, blue: 0.93)

    private static let disc = adaptive(light: (1, 1, 1), dark: (0.20, 0.24, 0.26))
    private static let rim = adaptive(light: (0.88, 0.89, 0.90), dark: (0.13, 0.15, 0.17))

    /// The slightly hollow top of the Guard.
    static func surface(radius: CGFloat) -> RadialGradient {
        RadialGradient(colors: [disc, rim], center: UnitPoint(x: 0.5, y: 0.42), startRadius: radius * 0.4, endRadius: radius * 1.1)
    }

    private static func adaptive(light: (Double, Double, Double), dark: (Double, Double, Double)) -> Color {
        Color(uiColor: UIColor { traits in
            let (red, green, blue) = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: red, green: green, blue: blue, alpha: 1)
        })
    }
}

/// The Guard's light. It runs down with a countdown.
struct LightRing: View {
    let color: Color?
    /// 1 is the whole ring.
    let left: Double
    let pulses: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let width = 7.0

    var body: some View {
        ZStack {
            Circle().inset(by: 5).strokeBorder(Theme.unlit.opacity(0.55), lineWidth: Self.width)
            if let color {
                let light = Circle().inset(by: 5 + Self.width / 2)
                    .trim(from: 0, to: left)
                    .stroke(color, lineWidth: Self.width)
                    .rotationEffect(.degrees(-90))
                    .animation(reduceMotion ? nil : .linear(duration: 1), value: left)
                if pulses, !reduceMotion {
                    light.phaseAnimator([1, 0.3]) { ring, opacity in ring.opacity(opacity) } animation: { _ in .easeInOut(duration: 0.7) }
                } else {
                    light
                }
            }
        }
    }
}
